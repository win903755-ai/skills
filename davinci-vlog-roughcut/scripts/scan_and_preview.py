#!/usr/bin/env python3
"""Scan Sony a6700 MP4s losslessly, sort chronologically, and render LUT-graded 3x2 contact sheets."""

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LUT = r"D:\temp\slog\SonyLookProfiles_SLog3_SGamut3Cine\1_SGamut3CineSLog3_To_LC-709.cube"
DEFAULT_GOPRO_LUT = r"D:\temp\GPLOG2_to_Rec709_65_EV+1.8_Rolloff_v2.cube"


def resolve_bin(name: str, override: str | None) -> str:
    if override:
        return override
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"'{name}' not found on PATH. Install {name} or pass --{name}.")
    return found


def parse_fps(rate_str: str) -> float:
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        den_f = float(den)
        return float(num) / den_f if den_f else 24.0
    return float(rate_str or 24.0)


def parse_creation_time(raw: str | None, fallback_mtime: float) -> datetime:
    if raw:
        cleaned = raw.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(cleaned)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback_mtime, tz=timezone.utc)


def probe_clip(path: Path, ffprobe_bin: str) -> dict:
    cmd = [
        ffprobe_bin, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fmt_tags = fmt.get("tags", {})
    v_tags = v_stream.get("tags", {})
    raw_ctime = fmt_tags.get("creation_time") or v_tags.get("creation_time")
    tc = fmt_tags.get("timecode") or v_tags.get("timecode")
    if not tc:
        for s in streams:
            tc = (s.get("tags") or {}).get("timecode")
            if tc:
                break
    dt_utc = parse_creation_time(raw_ctime, path.stat().st_mtime)
    handler = str(v_tags.get("handler_name") or fmt_tags.get("encoder") or "")
    is_gopro = ("gopro" in handler.lower()) or ("100gopro" in str(path.parent).lower())

    return {
        "path": str(path.resolve()),
        "filename": path.name,
        "camera": "gopro_log" if is_gopro else "sony_slog3",
        "duration_sec": round(float(fmt.get("duration") or v_stream.get("duration") or 0.0), 4),
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "fps": round(parse_fps(v_stream.get("r_frame_rate", "24/1")), 4),
        "timecode": tc,
        "has_audio": a_stream is not None,
        "creation_time_utc": dt_utc.isoformat(),
        "sort_ts": dt_utc.timestamp(),
    }


def build_contact_sheet(
    clip: dict, dest_png: Path, ffmpeg_bin: str, lut_path: Path | None, gopro_lut_path: Path | None = None
) -> None:
    """Render a 3x2 preview grid with optional Rec.709 preview LUT (never modifies source MP4)."""
    dur = max(clip["duration_sec"], 0.5)
    step = max(dur / 6.0, 0.1)
    vf_parts = [f"fps=1/{step:.4f}", "scale=640:-2"]
    active_lut = gopro_lut_path if clip.get("camera") == "gopro_log" else lut_path
    if active_lut and active_lut.exists():
        # Escape backslashes and colons for ffmpeg filtergraph on Windows
        lut_esc = str(active_lut).replace("\\", "/").replace(":", r"\:")
        vf_parts.append(f"lut3d='{lut_esc}'")
    else:
        vf_parts.append("eq=contrast=1.25:saturation=1.35")
    vf_parts.append("tile=3x2")

    cmd = [
        ffmpeg_bin, "-y", "-v", "error", "-i", clip["path"],
        "-frames:v", "1", "-vf", ",".join(vf_parts), str(dest_png),
    ]
    subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan MP4s and render LUT-graded 3x2 previews.")
    parser.add_argument("source_dir", help="Root folder containing .MP4 clips (recursive)")
    parser.add_argument("--out", default="./roughcut_work", help="Output working directory")
    parser.add_argument("--lut", default=DEFAULT_LUT, help="Preview .cube LUT path for Sony S-Log3")
    parser.add_argument("--gopro-lut", default=DEFAULT_GOPRO_LUT, help="Preview .cube LUT path for GoPro GPLOG2")
    parser.add_argument("--jump-hours", type=float, default=2.0, help="Gap hours flagged as time_jump")
    parser.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    parser.add_argument("--ffprobe", help="Explicit path to ffprobe executable")
    args = parser.parse_args()

    ffmpeg_bin = resolve_bin("ffmpeg", args.ffmpeg)
    ffprobe_bin = resolve_bin("ffprobe", args.ffprobe)

    src_root = Path(args.source_dir)
    if not src_root.exists():
        print(f"Error: source_dir not found: {src_root}", file=sys.stderr)
        sys.exit(1)

    mp4s = sorted({
        p.resolve()
        for p in src_root.rglob("*")
        if p.is_file() and p.suffix.lower() == ".mp4" and "_slowmo_24fps" not in p.parts
    })
    if not mp4s:
        print("No .MP4 files found.", file=sys.stderr)
        sys.exit(1)

    out_dir = Path(args.out).resolve()
    preview_dir = out_dir / "previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    lut_path = Path(args.lut) if args.lut else None
    gopro_lut_path = Path(args.gopro_lut) if args.gopro_lut else None

    clips = [probe_clip(p, ffprobe_bin) for p in mp4s]
    clips.sort(key=lambda c: (c["sort_ts"], c["filename"]))

    prev_dt: datetime | None = None
    manifest_clips = []
    for idx, clip in enumerate(clips, start=1):
        cur_dt = datetime.fromisoformat(clip["creation_time_utc"])
        time_jump = False
        if prev_dt is not None:
            gap_hours = (cur_dt - prev_dt).total_seconds() / 3600.0
            if cur_dt.date() != prev_dt.date() or gap_hours >= args.jump_hours:
                time_jump = True
        prev_dt = cur_dt

        preview_png = preview_dir / f"{idx:03d}_{Path(clip['filename']).stem}.png"
        build_contact_sheet(clip, preview_png, ffmpeg_bin, lut_path, gopro_lut_path)

        clip.update({
            "index": idx,
            "time_jump_before": time_jump,
            "preview_png": str(preview_png),
            # Fields for AI batch annotation:
            "shot_type": "Wide_大景",       # Wide_大景 | Cutaway_空鏡特寫 | Subject_人物美食
            "lighting": "Day_晴天",         # Day_晴天 | Overcast_陰天 | Indoor_室內 | Night_夜景
            "tier": "yellow",              # green | yellow | red
            "in_sec": 0.0,
            "out_sec": min(3.0, clip["duration_sec"]),
            "notes": "",
        })
        manifest_clips.append(clip)

    manifest = {
        "source_dir": str(src_root.resolve()),
        "lut_used_for_preview": str(lut_path) if (lut_path and lut_path.exists()) else "fallback_eq",
        "gopro_lut_used_for_preview": str(gopro_lut_path) if (gopro_lut_path and gopro_lut_path.exists()) else "fallback_eq",
        "clip_count": len(manifest_clips),
        "clips": manifest_clips,
    }
    manifest_path = out_dir / "roughcut_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Scanned {len(manifest_clips)} clips -> {manifest_path}")


if __name__ == "__main__":
    main()
