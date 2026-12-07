#!/usr/bin/env python3
"""Inspect an exported DaVinci Resolve video in a single FFmpeg pass + extract cut strips."""

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path


def resolve_bin(name: str, override: str | None) -> str:
    if override:
        return override
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"'{name}' not found on PATH.")
    return found


def parse_fps(rate_str: str) -> float:
    if "/" in (rate_str or ""):
        num, den = rate_str.split("/", 1)
        den_f = float(den)
        return round(float(num) / den_f, 4) if den_f else 24.0
    return round(float(rate_str or 24.0), 4)


def parse_ts(ts_str: str) -> float:
    parts = ts_str.strip().split(":")
    if len(parts) == 1:
        return float(parts[0])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"Invalid timestamp: {ts_str}")


def fmt_ts(sec: float) -> str:
    mm = int(sec // 60)
    ss = sec % 60
    return f"{mm:02d}:{ss:05.2f}"


def probe_media(video_path: Path, ffprobe_bin: str) -> dict:
    cmd = [
        ffprobe_bin, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(video_path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})

    pix_fmt = v.get("pix_fmt", "")
    bits = v.get("bits_per_raw_sample") or ("10" if "10le" in pix_fmt or "10be" in pix_fmt or "p010" in pix_fmt else "8")
    return {
        "file": str(video_path.resolve()),
        "duration_sec": round(float(fmt.get("duration") or v.get("duration") or 0.0), 3),
        "size_mb": round(video_path.stat().st_size / (1024 * 1024), 2),
        "video": {
            "codec": v.get("codec_name"),
            "width": v.get("width"),
            "height": v.get("height"),
            "fps": parse_fps(v.get("r_frame_rate", "24/1")),
            "pix_fmt": pix_fmt,
            "bit_depth": int(bits) if str(bits).isdigit() else bits,
            "color_space": v.get("color_space"),
            "color_transfer": v.get("color_transfer"),
            "color_primaries": v.get("color_primaries"),
        },
        "audio": {
            "codec": a.get("codec_name"),
            "sample_rate": int(a.get("sample_rate") or 0) if a else 0,
            "channels": a.get("channels") if a else 0,
        },
    }


def single_pass_scan(video_path: Path, ffmpeg_bin: str, scene_thresh: float) -> dict:
    """Run blackdetect, ebur128, and scene cut detection in a single decode pass."""
    fc = (
        f"[0:v]split=2[vb][vs];"
        f"[vb]blackdetect=d=0.1:pix_th=0.05[vb_out];"
        f"[vs]select='gt(scene,{scene_thresh})',showinfo[vs_out];"
        f"[0:a]ebur128=peak=true[a_out]"
    )
    cmd = [
        ffmpeg_bin, "-v", "info", "-i", str(video_path),
        "-filter_complex", fc,
        "-map", "[vb_out]", "-map", "[vs_out]", "-map", "[a_out]",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    stderr = res.stderr

    blacks = []
    for m in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", stderr):
        blacks.append({
            "start_sec": round(float(m.group(1)), 3),
            "end_sec": round(float(m.group(2)), 3),
            "duration_sec": round(float(m.group(3)), 3),
        })

    raw_cuts = []
    for line in stderr.splitlines():
        if "pts_time:" in line and "Parsed_showinfo" in line:
            m = re.search(r"pts_time:([\d.]+)", line)
            if m:
                raw_cuts.append(float(m.group(1)))

    cuts = []
    for t in sorted(raw_cuts):
        if not cuts or (t - cuts[-1]) >= 0.8:
            cuts.append(round(t, 3))

    lufs_matches = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", stderr)
    peak_matches = re.findall(r"Peak:\s*(-?[\d.]+)\s*dBFS", stderr)
    return {
        "blacks": blacks,
        "cuts_sec": cuts,
        "integrated_lufs": float(lufs_matches[-1]) if lufs_matches else None,
        "true_peak_dbfs": float(peak_matches[-1]) if peak_matches else None,
    }


def extract_strips(
    video_path: Path,
    timestamps: list[float],
    strips_dir: Path,
    ffmpeg_bin: str,
    tonemap: bool,
) -> list[dict]:
    strips_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for idx, t in enumerate(timestamps, 1):
        start_s = max(0.0, t - 1.5)
        out_png = strips_dir / f"cut_{idx:03d}_{int(t // 60):02d}m{int(t % 60):02d}s.png"
        vf_parts = ["fps=2.5", "scale=480:-1"]
        if tonemap:
            vf_parts.extend([
                "zscale=t=linear:npl=100",
                "format=gbrpf32le",
                "zscale=p=bt709",
                "tonemap=hable",
                "zscale=t=bt709:m=bt709:r=tv",
                "format=yuv420p",
            ])
        vf_parts.append("tile=8x1")
        cmd = [
            ffmpeg_bin, "-y", "-ss", f"{start_s:.3f}", "-t", "3.2",
            "-i", str(video_path),
            "-vf", ",".join(vf_parts),
            "-frames:v", "1", str(out_png), "-loglevel", "error",
        ]
        subprocess.run(cmd, check=True)
        results.append({
            "index": idx,
            "cut_sec": round(t, 3),
            "cut_tc": fmt_ts(t),
            "strip_png": str(out_png.resolve()),
        })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Single-pass export QC scanner for DaVinci Resolve outputs.")
    parser.add_argument("video", help="Path to exported .mp4 or .mkv file")
    parser.add_argument("--out", required=True, help="Working directory for export_qc_report.json and strips/")
    parser.add_argument("--scene-thresh", type=float, default=0.25, help="FFmpeg scene threshold (default: 0.25)")
    parser.add_argument("--timestamps", help="Comma-separated timestamps (e.g. 00:04,01:32,03:39) to skip full scan")
    parser.add_argument("--tonemap", action="store_true", help="Apply PQ->Rec.709 Hable tonemap on preview strips")
    parser.add_argument("--ffmpeg", help="Override ffmpeg binary path")
    parser.add_argument("--ffprobe", help="Override ffprobe binary path")
    args = parser.parse_args()

    video_path = Path(args.video)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = resolve_bin("ffmpeg", args.ffmpeg)
    ffprobe_bin = resolve_bin("ffprobe", args.ffprobe)

    meta = probe_media(video_path, ffprobe_bin)
    if args.timestamps:
        ts_list = [parse_ts(x) for x in args.timestamps.split(",") if x.strip()]
        scan = {"blacks": [], "cuts_sec": ts_list, "integrated_lufs": None, "true_peak_dbfs": None}
    else:
        scan = single_pass_scan(video_path, ffmpeg_bin, args.scene_thresh)
        ts_list = scan["cuts_sec"]

    strips = extract_strips(video_path, ts_list, out_dir / "strips", ffmpeg_bin, args.tonemap)
    report = {
        "metadata": meta,
        "loudness": {
            "integrated_lufs": scan["integrated_lufs"],
            "true_peak_dbfs": scan["true_peak_dbfs"],
        },
        "black_segments": scan["blacks"],
        "detected_cuts_count": len(strips),
        "cuts": strips,
    }
    report_path = out_dir / "export_qc_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"QC report written -> {report_path} (cuts={len(strips)}, blacks={len(scan['blacks'])}, LUFS={scan['integrated_lufs']})")


if __name__ == "__main__":
    main()
