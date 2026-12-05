#!/usr/bin/env python3
"""Assemble annotated roughcut_manifest.json into a 24fps FCPXML timeline for DaVinci Resolve."""

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote


def sec_to_frames(sec: float, fps_num: int, fps_den: int) -> int:
    return max(0, int(round(sec * fps_num / fps_den)))


def frames_to_fcpxml(frames: int, fps_num: int, fps_den: int) -> str:
    if frames == 0:
        return "0s"
    return f"{frames * fps_den}/{fps_num}s"


def tc_to_frames(tc: str | None, fps_num: int, fps_den: int) -> int:
    if not tc:
        return 0
    parts = tc.replace(";", ":").split(":")
    if len(parts) != 4:
        return 0
    hh, mm, ss, ff = (int(p) for p in parts)
    nominal = round(fps_num / fps_den)
    total_frames = ((hh * 3600) + (mm * 60) + ss) * nominal + ff
    return total_frames


def file_uri(path_str: str) -> str:
    posix = Path(path_str).resolve().as_posix().lstrip("/")
    if sys.platform == "win32":
        return "file:///" + posix
    return "file://localhost/" + quote(posix, safe="/:")


def build_scene_sequence(greens: list[dict], wide_streak: int) -> list[dict]:
    """Group green clips into scenes (>=1h or time_jump_before) and keep cutaways in-scene."""
    scenes: list[list[dict]] = []
    prev_ts = None
    for c in greens:
        ts = float(c.get("sort_ts") or 0)
        new_scene = (not scenes) or bool(c.get("time_jump_before")) or (prev_ts is not None and ts > 0 and (ts - prev_ts) >= 3600)
        if new_scene:
            scenes.append([])
        scenes[-1].append(c)
        if ts > 0:
            prev_ts = ts

    sequence_items: list[dict] = []
    for scene_clips in scenes:
        used_as_buffer: set[int] = set()
        wide_count = 0
        for i, clip in enumerate(scene_clips):
            if id(clip) in used_as_buffer:
                continue
            if clip.get("shot_type") == "Wide_大景":
                if wide_count >= wide_streak:
                    buf = None
                    for j in range(i + 1, len(scene_clips)):
                        cand = scene_clips[j]
                        if id(cand) not in used_as_buffer and cand.get("shot_type") == "Cutaway_空鏡特寫":
                            if cand.get("lighting") == clip.get("lighting"):
                                buf = cand
                                break
                            if buf is None:
                                buf = cand
                    if buf is not None:
                        used_as_buffer.add(id(buf))
                        sequence_items.append({"kind": "clip", "clip": buf, "reason": "大景疲乏緩衝空鏡（同場景）"})
                        wide_count = 0
                wide_count += 1
            else:
                wide_count = 0
            sequence_items.append({"kind": "clip", "clip": clip, "reason": ""})
    return sequence_items


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 24fps FCPXML from roughcut_manifest.json.")
    parser.add_argument("manifest", help="Path to annotated roughcut_manifest.json")
    parser.add_argument("--out", default="./roughcut_timeline.fcpxml", help="Output .fcpxml path")
    parser.add_argument("--fps", choices=["24", "23.976"], default="24", help="Timeline frame rate")
    parser.add_argument("--jcut", type=float, default=1.2, help="J-Cut audio pre-roll seconds")
    parser.add_argument("--wide-streak", type=int, default=3, help="Consecutive Wide shots before inserting cutaway")
    parser.add_argument("--tail-gap", type=float, default=30.0, help="Gap seconds before yellow backup clips")
    args = parser.parse_args()

    fps_num, fps_den = (24, 1) if args.fps == "24" else (24000, 1001)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    clips = manifest.get("clips", [])

    greens = [c for c in clips if c.get("tier") == "green"]
    yellows = [c for c in clips if c.get("tier") == "yellow"]
    sequence_items = build_scene_sequence(greens, args.wide_streak)
    tail_clips = [{"clip": c, "label": "🟡 備選區"} for c in yellows]

    # Build FCPXML 1.9
    fcpxml = ET.Element("fcpxml", version="1.9")
    resources = ET.SubElement(fcpxml, "resources")
    ET.SubElement(
        resources, "format", id="r1", name=f"FFVideoFormat1080p{args.fps}",
        frameDuration=f"{fps_den}/{fps_num}s", width="3840", height="2160",
    )

    asset_ids: dict[str, str] = {}
    for idx, c in enumerate(clips, start=2):
        rid = f"r{idx}"
        asset_ids[c["path"]] = rid
        src_fps_num = int(round(c["fps"] * 1000)) if abs(c["fps"] - round(c["fps"])) > 0.01 else int(round(c["fps"]))
        src_fps_den = 1000 if abs(c["fps"] - round(c["fps"])) > 0.01 else 1
        start_fr = tc_to_frames(c.get("timecode"), src_fps_num, src_fps_den)
        dur_fr = sec_to_frames(c["duration_sec"], src_fps_num, src_fps_den)
        asset_el = ET.SubElement(
            resources, "asset", id=rid, name=c["filename"],
            start=frames_to_fcpxml(start_fr, src_fps_num, src_fps_den),
            duration=frames_to_fcpxml(dur_fr, src_fps_num, src_fps_den),
            hasVideo="1", hasAudio="1" if c.get("has_audio") else "0",
        )
        ET.SubElement(asset_el, "media-rep", kind="original-media", src=file_uri(c["path"]))

    library = ET.SubElement(fcpxml, "library")
    event = ET.SubElement(library, "event", name="Vlog Rough Cut")
    project = ET.SubElement(event, "project", name="RoughCut_24fps")
    sequence = ET.SubElement(project, "sequence", format="r1", tcStart="0s", tcFormat="NDF")
    spine = ET.SubElement(sequence, "spine")

    cursor_fr = 0
    jcut_fr = sec_to_frames(args.jcut, fps_num, fps_den)
    audio_lane_toggle = 0

    for idx, item in enumerate(sequence_items):
        if item["kind"] == "gap":
            g_fr = sec_to_frames(item["dur_sec"], fps_num, fps_den)
            gap_el = ET.SubElement(
                spine, "gap", name="Transition_Gap",
                offset=frames_to_fcpxml(cursor_fr, fps_num, fps_den),
                duration=frames_to_fcpxml(g_fr, fps_num, fps_den), start="0s",
            )
            ET.SubElement(
                gap_el, "marker", start="0s", duration=frames_to_fcpxml(1, fps_num, fps_den),
                value=item["reason"],
            )
            cursor_fr += g_fr
            continue

        c = item["clip"]
        rid = asset_ids[c["path"]]
        src_fps_num = int(round(c["fps"] * 1000)) if abs(c["fps"] - round(c["fps"])) > 0.01 else int(round(c["fps"]))
        src_fps_den = 1000 if abs(c["fps"] - round(c["fps"])) > 0.01 else 1
        in_sec = float(c.get("in_sec", 0.0))
        out_sec = float(c.get("out_sec", min(3.0, c["duration_sec"])))
        in_fr = sec_to_frames(in_sec, fps_num, fps_den)
        out_fr = sec_to_frames(out_sec, fps_num, fps_den)
        dur_fr = max(24, out_fr - in_fr)

        asset_start_fr = tc_to_frames(c.get("timecode"), src_fps_num, src_fps_den)
        in_src_fr = sec_to_frames(in_sec, src_fps_num, src_fps_den)
        clip_start_str = frames_to_fcpxml(asset_start_fr + in_src_fr, src_fps_num, src_fps_den)

        clip_el = ET.SubElement(
            spine, "asset-clip", name=c["filename"], ref=rid,
            offset=frames_to_fcpxml(cursor_fr, fps_num, fps_den),
            start=clip_start_str,
            duration=frames_to_fcpxml(dur_fr, fps_num, fps_den),
            audioRole="dialogue",
        )
        # Add J-Cut staggered audio pre-roll if clip has enough head handle and follows another clip
        if idx > 0 and c.get("has_audio") and in_fr >= jcut_fr:
            audio_lane_toggle = -1 if audio_lane_toggle != -1 else -2
            jcut_src_fr = sec_to_frames(args.jcut, src_fps_num, src_fps_den)
            jcut_start_str = frames_to_fcpxml(max(asset_start_fr, asset_start_fr + in_src_fr - jcut_src_fr), src_fps_num, src_fps_den)
            ET.SubElement(
                clip_el, "asset-clip", name=f"{c['filename']}_JCut", ref=rid,
                lane=str(audio_lane_toggle),
                offset=jcut_start_str,
                start=jcut_start_str,
                duration=frames_to_fcpxml(jcut_fr, fps_num, fps_den),
                enabled="1",
            )

        tag_text = f"[{c.get('shot_type')}|{c.get('lighting')}] {item['reason']}".strip()
        ET.SubElement(
            clip_el, "marker", start=clip_start_str,
            duration=frames_to_fcpxml(1, fps_num, fps_den), value=tag_text,
        )
        ET.SubElement(
            clip_el, "keyword", start=clip_start_str,
            duration=frames_to_fcpxml(dur_fr, fps_num, fps_den),
            value=f"{c.get('shot_type')}, {c.get('lighting')}, {c.get('tier')}",
        )
        cursor_fr += dur_fr

    # Tail backup area (30s gap + yellow full clips)
    if tail_clips:
        gap_fr = sec_to_frames(args.tail_gap, fps_num, fps_den)
        gap_el = ET.SubElement(
            spine, "gap", name="Backup_Area_Gap",
            offset=frames_to_fcpxml(cursor_fr, fps_num, fps_den),
            duration=frames_to_fcpxml(gap_fr, fps_num, fps_den), start="0s",
        )
        ET.SubElement(
            gap_el, "marker", start="0s", duration=frames_to_fcpxml(1, fps_num, fps_den),
            value="🟡 以下為備選區與未用空鏡（非主線）",
        )
        cursor_fr += gap_fr

        for entry in tail_clips:
            c = entry["clip"]
            rid = asset_ids[c["path"]]
            src_fps_num = int(round(c["fps"] * 1000)) if abs(c["fps"] - round(c["fps"])) > 0.01 else int(round(c["fps"]))
            src_fps_den = 1000 if abs(c["fps"] - round(c["fps"])) > 0.01 else 1
            dur_fr = max(24, sec_to_frames(c["duration_sec"], fps_num, fps_den))
            tail_start_fr = tc_to_frames(c.get("timecode"), src_fps_num, src_fps_den)
            tail_start_str = frames_to_fcpxml(tail_start_fr, src_fps_num, src_fps_den)
            clip_el = ET.SubElement(
                spine, "asset-clip", name=c["filename"], ref=rid,
                offset=frames_to_fcpxml(cursor_fr, fps_num, fps_den),
                start=tail_start_str,
                duration=frames_to_fcpxml(dur_fr, fps_num, fps_den),
            )
            ET.SubElement(
                clip_el, "marker", start=tail_start_str,
                duration=frames_to_fcpxml(1, fps_num, fps_den),
                value=f"{entry['label']} [{c.get('shot_type')}|{c.get('lighting')}]",
            )
            cursor_fr += dur_fr

    sequence.set("duration", frames_to_fcpxml(cursor_fr, fps_num, fps_den))
    ET.indent(fcpxml, space="  ")
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(fcpxml).write(out_path, encoding="utf-8", xml_declaration=True)
    print(f"Wrote FCPXML ({len(sequence_items)} main items, {len(tail_clips)} backup items) -> {out_path}")


if __name__ == "__main__":
    main()
