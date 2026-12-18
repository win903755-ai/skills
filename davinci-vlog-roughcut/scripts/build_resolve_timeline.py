#!/usr/bin/env python3
"""Build a 24fps DaVinci Resolve timeline directly from roughcut_manifest.json.

Bypasses Windows FCPXML Drop-Frame / non-ASCII path issues by binding MediaPoolItem
objects via MediaPool.AppendToTimeline, and optionally splits slow_mo (fps >= 50)
clips into lossless 24fps video (-itsscale 2.5 -c:v copy) + 48kHz original-speed WAV.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RESOLVE_MODULES = r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules"
if RESOLVE_MODULES not in sys.path:
    sys.path.append(RESOLVE_MODULES)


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
    for s_idx, scene_clips in enumerate(scenes):
        # Keep cutaways in chronological order; pull only from the SAME scene when wide_streak hits
        used_as_buffer: set[int] = set()
        scene_items: list[dict] = []
        wide_count = 0

        for i, clip in enumerate(scene_clips):
            if id(clip) in used_as_buffer:
                continue
            if clip.get("shot_type") == "Wide_大景":
                if wide_count >= wide_streak:
                    # Look ahead in the SAME scene for an unused cutaway (prefer same lighting)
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
                        scene_items.append({"kind": "clip", "clip": buf, "reason": "大景疲乏緩衝空鏡（同場景）"})
                        wide_count = 0
                wide_count += 1
            else:
                wide_count = 0

            scene_items.append({"kind": "clip", "clip": clip, "reason": ""})

        sequence_items.extend(scene_items)
    return sequence_items


def ensure_slowmo_split(clip: dict, out_dir: Path, ffmpeg: str) -> tuple[Path, Path | None]:
    """Create lossless 24fps slow-mo MP4 + 48kHz original-speed WAV if not already cached."""
    out_dir.mkdir(parents=True, exist_ok=True)
    src = Path(clip["path"])
    stem = f"{clip.get('index', 0):03d}_{src.stem}"
    slow_mp4 = out_dir / f"{stem}_slowmo24.mp4"
    orig_wav = out_dir / f"{stem}_orig.wav"

    scale = round(float(clip["fps"]) / 24.0, 4)
    if not slow_mp4.exists():
        subprocess.run(
            [ffmpeg, "-y", "-itsscale", str(scale), "-i", str(src), "-c:v", "copy", "-an", str(slow_mp4)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    if clip.get("has_audio") and not orig_wav.exists():
        orig_dur = float(clip.get("duration_sec", 0.0))
        in_s = float(clip.get("in_sec", 0.0))
        out_s = float(clip.get("out_sec", min(3.0, orig_dur)))
        needed_sec = (out_s - in_s) * scale + 2.5
        if orig_dur > 1.5 and orig_dur < needed_sec:
            tmp_raw = out_dir / f"{stem}_raw_tmp.wav"
            subprocess.run(
                [ffmpeg, "-y", "-i", str(src), "-vn", "-acodec", "pcm_s16le", "-ar", "48000", str(tmp_raw)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            seg_start = min(1.0, max(0.2, orig_dur * 0.2))
            seg_len = max(1.0, orig_dur - seg_start - 0.3)
            trim_end = max(1.0, orig_dur - 0.25)
            # Repeat middle ambient segment if needed to cover slow-mo + J-Cut + handle
            loops = max(1, int((needed_sec - trim_end) // max(0.5, seg_len - 0.4)) + 1)
            seg_tmp = out_dir / f"{stem}_seg_tmp.wav"
            subprocess.run(
                [ffmpeg, "-y", "-ss", f"{seg_start:.3f}", "-t", f"{seg_len:.3f}", "-i", str(tmp_raw),
                 "-af", f"aloop=loop={loops - 1}:size=2147483647", "-t", f"{needed_sec - trim_end + 1.0:.3f}",
                 "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(seg_tmp)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [ffmpeg, "-y", "-i", str(tmp_raw), "-i", str(seg_tmp),
                 "-filter_complex", f"[0:a]atrim=0:{trim_end:.3f},asetpts=PTS-STARTPTS[a0];[1:a]asetpts=PTS-STARTPTS[a1];[a0][a1]acrossfade=d=0.4:c1=tri:c2=tri[out]",
                 "-map", "[out]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(orig_wav)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            tmp_raw.unlink(missing_ok=True)
            seg_tmp.unlink(missing_ok=True)
        else:
            subprocess.run(
                [ffmpeg, "-y", "-i", str(src), "-vn", "-acodec", "pcm_s16le", "-ar", "48000", str(orig_wav)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
    return slow_mp4, (orig_wav if clip.get("has_audio") else None)


def find_or_create_bin(mp, root, name: str):
    for b in root.GetSubFolderList():
        if b.GetName() == name:
            return b
    return mp.AddSubFolder(root, name)


def tc_to_frames_24(tc: str | None) -> int:
    if not tc:
        return 0
    parts = tc.replace(";", ":").split(":")
    if len(parts) != 4:
        return 0
    hh, mm, ss, ff = (int(p) for p in parts)
    return ((hh * 3600) + (mm * 60) + ss) * 24 + ff


def measure_volume(path_str: str, ffmpeg: str, ss: float = 0.0, dur: float = 6.0) -> tuple[float, float]:
    """Return (mean_db, max_db) for clip audio via ffmpeg volumedetect."""
    try:
        res = subprocess.run(
            [ffmpeg, "-hide_banner", "-ss", f"{max(0.0, ss):.2f}", "-t", f"{max(1.0, dur):.2f}", "-i", path_str, "-vn", "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
        )
        m_mean = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", res.stderr)
        m_max = re.search(r"max_volume:\s*([-\d.]+)\s*dB", res.stderr)
        mean_db = float(m_mean.group(1)) if m_mean else -99.0
        max_db = float(m_max.group(1)) if m_max else -99.0
        return mean_db, max_db
    except Exception:
        return -99.0, -99.0


def apply_clip_volume(res_a, mean_db: float, target_db: float = -29.0) -> None:
    """Balance Clip AudioVolume in-place without boosting pure noise floors."""
    if not res_a:
        return
    if mean_db > -26.0:
        res_a[0].SetProperty("AudioVolume", round(-28.0 - mean_db, 1))
    elif -48.0 <= mean_db < -30.0:
        res_a[0].SetProperty("AudioVolume", round(min(12.0, target_db - mean_db), 1))


def resolve_slowmo_dir(args_slowmo_dir: str | None, manifest: dict) -> Path:
    """Resolve _slowmo_24fps output folder inside the source media root (never conversation scratch)."""
    if args_slowmo_dir:
        return Path(args_slowmo_dir)
    source_dir = manifest.get("source_dir")
    if source_dir:
        return Path(source_dir) / "_slowmo_24fps"
    parent_dirs = [str(Path(c["path"]).parent) for c in manifest.get("clips", []) if c.get("path")]
    if parent_dirs:
        try:
            common_root = Path(os.path.commonpath(parent_dirs))
            return common_root / "_slowmo_24fps"
        except ValueError:
            pass
    raise RuntimeError("Cannot determine source media root for _slowmo_24fps; pass --slowmo-dir explicitly.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 24fps DaVinci Resolve timeline directly from manifest.")
    parser.add_argument("manifest", help="Path to annotated roughcut_manifest.json")
    parser.add_argument("--timeline", default="RoughCut_24fps", help="Target timeline name")
    parser.add_argument("--fps", type=int, default=24, help="Timeline frame rate (default 24)")
    parser.add_argument("--jcut", type=float, default=1.2, help="J-Cut audio pre-roll seconds")
    parser.add_argument("--wide-streak", type=int, default=3, help="Consecutive Wide shots before inserting cutaway")
    parser.add_argument("--tail-gap", type=float, default=30.0, help="Gap seconds before backup clips")
    parser.add_argument("--slowmo-dir", default=None, help="Directory for lossless slow-mo split files")
    parser.add_argument("--no-slowmo-split", action="store_true", help="Skip ffmpeg slow-mo split; use original clips")
    parser.add_argument("--jcut-min-mean-db", type=float, default=-32.0, help="Min mean_volume (dBFS) to apply J-Cut")
    parser.add_argument("--jcut-min-max-db", type=float, default=-18.0, help="Min max_volume (dBFS) to apply J-Cut")
    parser.add_argument("--no-transition-markers", action="store_true", help="Disable Purple/Blue transition suggestion markers")
    parser.add_argument("--no-auto-volume", action="store_true", help="Skip automatic per-clip AudioVolume balancing")
    parser.add_argument("--target-ambient-db", type=float, default=-29.0, help="Target mean_volume (dBFS) for ambient clips (default -29.0)")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="Path to ffmpeg executable")
    args = parser.parse_args()

    import DaVinciResolveScript as dvr  # noqa: E402

    manifest_path = Path(args.manifest).resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    clips = manifest.get("clips", [])
    slowmo_dir = resolve_slowmo_dir(args.slowmo_dir, manifest)

    greens = [c for c in clips if c.get("tier") == "green"]
    yellows = [c for c in clips if c.get("tier") == "yellow"]

    sequence_items = build_scene_sequence(greens, args.wide_streak)
    tail_clips = [{"clip": c, "label": "備選區"} for c in yellows]

    resolve = dvr.scriptapp("Resolve")
    if not resolve:
        raise RuntimeError("Cannot connect to DaVinci Resolve Studio (enable Local External Scripting).")
    proj = resolve.GetProjectManager().GetCurrentProject()
    mp = proj.GetMediaPool()
    root = mp.GetRootFolder()

    proj.SetSetting("timelineFrameRate", str(args.fps))

    pool_map = {}
    for b in root.GetSubFolderList():
        for item in b.GetClipList():
            pool_map[item.GetName()] = item
    for item in root.GetClipList():
        pool_map[item.GetName()] = item

    # Prepare lossless slow-mo splits if enabled
    slowmo_map: dict[str, tuple[object, object | None]] = {}
    if not args.no_slowmo_split:
        slow_targets = [
            it["clip"] for it in sequence_items
            if it["kind"] == "clip" and it["clip"].get("slow_mo") and float(it["clip"].get("fps", 0)) >= 50
        ]
        if slow_targets:
            slow_bin = find_or_create_bin(mp, root, "06_SlowMo_分軌")
            mp.SetCurrentFolder(slow_bin)
            to_import = []
            pending_pairs = []
            for c in slow_targets:
                v_path, a_path = ensure_slowmo_split(c, slowmo_dir, args.ffmpeg)
                if v_path.name not in pool_map:
                    to_import.append(str(v_path))
                if a_path and a_path.name not in pool_map:
                    to_import.append(str(a_path))
                pending_pairs.append((c["filename"], v_path.name, a_path.name if a_path else None))
            if to_import:
                imported = mp.ImportMedia(to_import) or []
                for item in imported:
                    pool_map[item.GetName()] = item
            for orig_name, v_name, a_name in pending_pairs:
                if v_name in pool_map:
                    slowmo_map[orig_name] = (pool_map[v_name], pool_map.get(a_name) if a_name else None)

    tl = mp.CreateEmptyTimeline(args.timeline)
    if not tl:
        raise RuntimeError(f"Failed to create timeline {args.timeline}")
    tl.SetSetting("timelineFrameRate", str(args.fps))
    if tl.GetTrackCount("audio") < 2:
        tl.AddTrack("audio")

    tl_start = tl.GetStartFrame()
    cursor_fr = 0
    jcut_tl_fr = int(round(args.jcut * args.fps))
    audio_track = 1
    markers_to_add = []
    transition_markers = []
    appended_main = 0
    appended_tail = 0

    # Precompute which indices are incoming/outgoing sides of a Purple Cross Dissolve suggestion
    purple_incoming = set()
    purple_outgoing = set()
    if not args.no_transition_markers:
        prev_l = None
        prev_clip_idx = None
        for idx, item in enumerate(sequence_items):
            if item["kind"] != "clip":
                continue
            cc = item["clip"]
            cl = cc.get("lighting")
            ij = bool(cc.get("time_jump_before"))
            ls = (
                prev_l is not None and cl is not None and prev_l != cl
                and (prev_l in ("Indoor_室內", "Night_夜景") or cl in ("Indoor_室內", "Night_夜景"))
            )
            if prev_clip_idx is not None and (ij or ls):
                purple_incoming.add(idx)
                purple_outgoing.add(prev_clip_idx)
                reason = "跨天/大時間跳躍" if ij else f"光線切換 ({prev_l} -> {cl})"
                # Store marker reason keyed by incoming idx
                item["_purple_reason"] = reason
            prev_l = cl
            prev_clip_idx = idx

    for idx, item in enumerate(sequence_items):
        if item["kind"] == "gap":
            g_fr = int(round(item["dur_sec"] * args.fps))
            markers_to_add.append((cursor_fr, "Red", "Gap", item["reason"], 1))
            cursor_fr += g_fr
            continue

        c = item["clip"]
        src_fps = float(c["fps"])
        in_sec = float(c.get("in_sec", 0.0))
        out_sec = float(c.get("out_sec", min(3.0, c["duration_sec"])))

        if "_purple_reason" in item:
            transition_markers.append((cursor_fr, -1, "Purple", "[建議 Cross Dissolve]", f"{item['_purple_reason']}，可按 Ctrl+T 加溶解轉場"))

        if c["filename"] in slowmo_map:
            v_item, a_item = slowmo_map[c["filename"]]
            # Frame index is preserved 1:1 in lossless 24fps slow-mo MP4
            v_in_fr = int(round(in_sec * src_fps))
            v_out_fr = max(v_in_fr + args.fps, int(round(out_sec * src_fps)))
            if idx in purple_incoming and v_out_fr - v_in_fr > args.fps + 15:
                v_in_fr = max(v_in_fr, 15)
            if idx in purple_outgoing:
                v_tot_fr = int(v_item.GetClipProperty("Frames") or 0)
                if v_tot_fr > v_in_fr + args.fps + 15:
                    v_out_fr = min(v_out_fr, v_tot_fr - 15)
            dur_tl_fr = v_out_fr - v_in_fr

            res_v = mp.AppendToTimeline([{
                "mediaPoolItem": v_item, "startFrame": v_in_fr, "endFrame": v_out_fr,
                "mediaType": 1, "trackIndex": 1, "recordFrame": tl_start + cursor_fr,
            }])
            if a_item:
                wav_tot_fr = int(a_item.GetClipProperty("Frames") or 0)
                a_in_fr = int(round(in_sec * args.fps))
                jcut_shift = 0
                a_rec_fr = tl_start + cursor_fr
                mean_db, max_db = measure_volume(c["path"], args.ffmpeg, in_sec, max(1.0, out_sec - in_sec))
                allow_jcut = (
                    idx > 0 and in_sec >= args.jcut and cursor_fr >= jcut_tl_fr
                    and (mean_db >= args.jcut_min_mean_db or max_db >= args.jcut_min_max_db)
                )
                if allow_jcut:
                    audio_track = 2 if audio_track == 1 else 1
                    jcut_shift = min(a_in_fr, jcut_tl_fr)
                    a_in_fr -= jcut_shift
                    a_rec_fr = tl_start + cursor_fr - jcut_shift
                    if not args.no_transition_markers:
                        transition_markers.append((max(0, (a_rec_fr - tl_start) + 1), 1, "Blue", "[建議 Audio Crossfade]", "J-Cut 環境音起點，可按 Ctrl+Shift+T 加淡入"))
                needed_a_fr = dur_tl_fr + jcut_shift
                if wav_tot_fr > 0 and a_in_fr + needed_a_fr > wav_tot_fr:
                    a_in_fr = max(0, wav_tot_fr - needed_a_fr)
                a_out_fr = a_in_fr + needed_a_fr
                if wav_tot_fr > 0:
                    a_out_fr = min(wav_tot_fr, a_out_fr)
                res_a = mp.AppendToTimeline([{
                    "mediaPoolItem": a_item, "startFrame": a_in_fr, "endFrame": a_out_fr,
                    "mediaType": 2, "trackIndex": audio_track, "recordFrame": a_rec_fr,
                }])
                if not args.no_auto_volume:
                    apply_clip_volume(res_a, mean_db, args.target_ambient_db)
        else:
            mp_item = pool_map.get(c["filename"])
            if not mp_item:
                print("MISSING:", c["filename"])
                continue
            in_src_fr = int(round(in_sec * src_fps))
            out_src_fr = max(in_src_fr + int(round(src_fps)), int(round(out_sec * src_fps)))

            # Compensate DaVinci's 1.001 Start TC shift when placing 23.976fps clips onto a 24.0fps timeline
            drift = 0
            if args.fps == 24 and abs(src_fps - 23.976) < 0.05:
                import math
                drift = math.ceil(tc_to_frames_24(c.get("timecode")) / 1001.0)
            tot_frames = int(mp_item.GetClipProperty("Frames") or 0)
            adj_in = max(0, in_src_fr - drift)
            adj_out = out_src_fr - drift
            min_head = int(round(0.6 * src_fps)) if idx in purple_incoming else 0
            min_tail = int(round(0.6 * src_fps)) if idx in purple_outgoing else 0
            if adj_in < min_head and adj_out - min_head >= int(round(src_fps)):
                adj_in = min_head
            if tot_frames > 0:
                # DaVinci shifts left_off by +drift; clamp adj_out so left_off + dur <= tot_frames - min_tail
                max_adj_out = tot_frames - drift - min_tail
                if adj_out > max_adj_out:
                    adj_out = max(adj_in + int(round(src_fps)), max_adj_out)
            dur_tl_fr = max(args.fps, int(round((adj_out - adj_in) * args.fps / src_fps)))

            res_v = mp.AppendToTimeline([{
                "mediaPoolItem": mp_item, "startFrame": adj_in, "endFrame": adj_out,
                "mediaType": 1, "trackIndex": 1, "recordFrame": tl_start + cursor_fr,
            }])
            if c.get("has_audio"):
                a_in_src_fr = adj_in
                a_rec_fr = tl_start + cursor_fr
                actual_jcut_src = min(int(round(args.jcut * src_fps)), adj_in)
                actual_jcut_tl = int(round(actual_jcut_src * args.fps / src_fps))
                mean_db, max_db = measure_volume(c["path"], args.ffmpeg, in_sec, max(1.0, out_sec - in_sec))
                allow_jcut = (
                    idx > 0 and actual_jcut_tl >= int(round(0.5 * args.fps)) and cursor_fr >= actual_jcut_tl
                    and (mean_db >= args.jcut_min_mean_db or max_db >= args.jcut_min_max_db)
                )
                if allow_jcut:
                    audio_track = 2 if audio_track == 1 else 1
                    a_in_src_fr = adj_in - actual_jcut_src
                    a_rec_fr = tl_start + cursor_fr - actual_jcut_tl
                    if not args.no_transition_markers:
                        transition_markers.append((max(0, (a_rec_fr - tl_start) + 1), 1, "Blue", "[建議 Audio Crossfade]", "J-Cut 環境音起點，可按 Ctrl+Shift+T 加淡入"))
                res_a = mp.AppendToTimeline([{
                    "mediaPoolItem": mp_item, "startFrame": a_in_src_fr, "endFrame": adj_out,
                    "mediaType": 2, "trackIndex": audio_track, "recordFrame": a_rec_fr,
                }])
                if not args.no_auto_volume:
                    apply_clip_volume(res_a, mean_db, args.target_ambient_db)

        color = "Cyan" if item["reason"] else "Green"
        title = f"[{c.get('shot_type')}|{c.get('lighting')}]"
        note = f"{item['reason']} {c.get('notes', '')}".strip()
        marker_offset = 15 if ("_purple_reason" in item and dur_tl_fr > 20) else 0
        markers_to_add.append((cursor_fr + marker_offset, color, title, note, 1))
        if res_v:
            appended_main += 1
            actual_end = res_v[0].GetEnd()
            if actual_end and actual_end > tl_start + cursor_fr:
                cursor_fr = actual_end - tl_start
            else:
                cursor_fr += dur_tl_fr
        else:
            cursor_fr += dur_tl_fr

    main_end_sec = cursor_fr / args.fps

    if tail_clips:
        gap_fr = int(round(args.tail_gap * args.fps))
        markers_to_add.append((cursor_fr, "Yellow", "Backup Area", "以下為備選區與未用空鏡（非主線）", 1))
        cursor_fr += gap_fr

        for entry in tail_clips:
            c = entry["clip"]
            mp_item = pool_map.get(c["filename"])
            if not mp_item:
                continue
            src_fps = float(c["fps"])
            dur_tl_fr = max(args.fps, int(round(c["duration_sec"] * args.fps)))
            end_src_fr = max(int(round(src_fps)), int(round(c["duration_sec"] * src_fps)))
            res_v = mp.AppendToTimeline([{
                "mediaPoolItem": mp_item, "startFrame": 0, "endFrame": end_src_fr,
                "mediaType": 1, "trackIndex": 1, "recordFrame": tl_start + cursor_fr,
            }])
            if c.get("has_audio"):
                mp.AppendToTimeline([{
                    "mediaPoolItem": mp_item, "startFrame": 0, "endFrame": end_src_fr,
                    "mediaType": 2, "trackIndex": 1, "recordFrame": tl_start + cursor_fr,
                }])
            markers_to_add.append((cursor_fr, "Yellow", entry["label"], f"[{c.get('shot_type')}|{c.get('lighting')}] {c.get('notes', '')}".strip(), 1))
            if res_v:
                appended_tail += 1
                actual_end = res_v[0].GetEnd()
                if actual_end and actual_end > tl_start + cursor_fr:
                    cursor_fr = actual_end - tl_start
                else:
                    cursor_fr += dur_tl_fr
            else:
                cursor_fr += dur_tl_fr

    used_marker_frames = set()
    for fr, col, name, note, dur in markers_to_add:
        tl.AddMarker(fr, col, name, note, dur)
        used_marker_frames.add(fr)
    for fr, step, col, name, note in transition_markers:
        m_fr = fr
        while m_fr in used_marker_frames and m_fr + step >= 0:
            m_fr += step
        tl.AddMarker(m_fr, col, name, note, 1)
        used_marker_frames.add(m_fr)

    print(f'Created timeline "{args.timeline}" | main={appended_main} ({main_end_sec:.2f}s) | tail={appended_tail} | markers={len(markers_to_add)}+{len(transition_markers)}')


if __name__ == "__main__":
    main()
