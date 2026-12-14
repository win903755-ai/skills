#!/usr/bin/env python3
"""Inspect an exported DaVinci Resolve video paired with its .drp project file."""

import argparse
import array
import concurrent.futures
import ctypes
import json
import re
import shutil
import struct
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

# Precompute 16-bit ST 2084 PQ EOTF lookup table (nits)
_M1 = 2610.0 / 16384.0
_M2 = (2523.0 / 4096.0) * 128.0
_C1 = 3424.0 / 4096.0
_C2 = (2413.0 / 4096.0) * 32.0
_C3 = (2392.0 / 4096.0) * 32.0
_PQ_LUT = [0.0] * 65536
for _i in range(65536):
    _vp = (_i / 65535.0) ** (1.0 / _M2)
    _num = _vp - _C1
    _PQ_LUT[_i] = 0.0 if _num <= 0.0 else 10000.0 * ((_num / max(_C2 - _C3 * _vp, 1e-12)) ** (1.0 / _M1))


def resolve_bin(name: str, override: str | None) -> str:
    if override:
        return override
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"'{name}' not found on PATH.")
    return found


def load_zstd_decompress():
    for dll in [
        r"C:\Program Files\Git\mingw64\bin\libzstd.dll",
        r"C:\Program Files\Blackmagic Design\DaVinci Resolve\PGTools\libzstd.dll",
    ]:
        if Path(dll).exists():
            lib = ctypes.CDLL(dll)
            lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
            lib.ZSTD_decompress.restype = ctypes.c_size_t
            return lib
    return None


def parse_fps(rate_str: str) -> float:
    if "/" in (rate_str or ""):
        num, den = rate_str.split("/", 1)
        den_f = float(den)
        return round(float(num) / den_f, 4) if den_f else 24.0
    return round(float(rate_str or 24.0), 4)


def fmt_ts(sec: float) -> str:
    mm = int(sec // 60)
    ss = sec % 60
    return f"{mm:02d}:{ss:05.2f}"


def pct(sorted_vals: list[float], p: float) -> float:
    idx = min(len(sorted_vals) - 1, max(0, int(round((p / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def probe_media(video_path: Path, ffprobe_bin: str) -> dict:
    cmd = [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(video_path)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    pix_fmt = v.get("pix_fmt", "")
    bits = v.get("bits_per_raw_sample") or ("10" if any(k in pix_fmt for k in ("10le", "10be", "p010")) else "8")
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


def decode_drp_body(hex_str: str, zstd_lib) -> bytes:
    if not hex_str or not zstd_lib:
        return b""
    b = bytes.fromhex(hex_str)
    idx = b.find(b"\x28\xb5\x2f\xfd")
    if idx < 0:
        return b""
    comp = b[idx:]
    dst = ctypes.create_string_buffer(262144)
    n = zstd_lib.ZSTD_decompress(dst, 262144, comp, len(comp))
    return dst.raw[:n] if 0 < n <= 262144 else b""


def parse_drp(drp_path: Path, out_dir: Path, fps: float) -> list[dict]:
    extract_dir = out_dir / "drp_extracted"
    with zipfile.ZipFile(drp_path) as z:
        z.extractall(extract_dir)
    zstd_lib = load_zstd_decompress()

    seq_files = sorted(extract_dir.glob("SeqContainer/*.xml"), key=lambda p: p.stat().st_size, reverse=True)
    if not seq_files:
        raise FileNotFoundError("No timeline XML found in .drp SeqContainer/")

    raw = seq_files[0].read_text(encoding="utf-8", errors="replace")
    clean = re.sub(r"<(/?)([\w]+)::([\w]+)", r"<\1\2__\3", re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw))
    root = ET.fromstring(clean)

    clips = []
    for vc in root.iter("Sm2TiVideoClip"):
        name = vc.findtext("Name") or "Unknown"
        st = int(vc.findtext("Start") or 0)
        dur = int(vc.findtext("Duration") or 0)
        bh = vc.findtext(".//ListMgt__LmVersion/Body") or ""
        dec = decode_drp_body(bh, zstd_lib)
        hdr = {}
        for z in ("Global", "Highlight", "Light", "Shadow", "Dark", "Black"):
            m = re.search(re.escape(z.encode()) + b"\x15(.{4})", dec, re.DOTALL)
            hdr[z] = round(struct.unpack("<f", m.group(1))[0], 2) if m else 0.0
        film = next((p.decode() for p in (b"250D", b"200T", b"500T", b"Provia") if p in dec), None)
        clips.append({"start_fr": st, "dur_fr": dur, "name": name, "hdr": hdr, "dehancer_film": film})

    clips.sort(key=lambda c: c["start_fr"])
    if not clips:
        return []
    tl_start = clips[0]["start_fr"]
    for i, c in enumerate(clips, 1):
        c["index"] = i
        c["start_sec"] = round((c["start_fr"] - tl_start) / fps, 3)
        c["dur_sec"] = round(c["dur_fr"] / fps, 3)
        c["tc"] = fmt_ts(c["start_sec"])
    return clips


def measure_clip_nits(args_tuple) -> dict:
    clip, video_path, ffmpeg_bin = args_tuple
    mid_sec = clip["start_sec"] + clip["dur_sec"] * 0.5
    cmd = [
        ffmpeg_bin, "-y", "-ss", f"{mid_sec:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", "scale=320:138",
        "-f", "rawvideo", "-pix_fmt", "rgb48le", "-", "-loglevel", "error",
    ]
    res = subprocess.run(cmd, capture_output=True)
    arr = array.array("H")
    arr.frombytes(res.stdout)
    n_pix = len(arr) // 3
    if n_pix == 0:
        return clip
    y_vals = [0.0] * n_pix
    max_rgb = 0.0
    lt1 = gt203 = 0
    for j in range(n_pix):
        k = j * 3
        nr, ng, nb = _PQ_LUT[arr[k]], _PQ_LUT[arr[k + 1]], _PQ_LUT[arr[k + 2]]
        y = 0.2627 * nr + 0.6780 * ng + 0.0593 * nb
        y_vals[j] = y
        if nr > max_rgb: max_rgb = nr
        if ng > max_rgb: max_rgb = ng
        if nb > max_rgb: max_rgb = nb
        if y < 1.0: lt1 += 1
        if y > 203.0: gt203 += 1
    y_vals.sort()
    clip["pq_nits"] = {
        "p01": round(pct(y_vals, 1), 2),
        "p05": round(pct(y_vals, 5), 2),
        "p50": round(pct(y_vals, 50), 1),
        "p95": round(pct(y_vals, 95), 1),
        "max_rgb": round(max_rgb, 1),
        "pct_lt1": round(lt1 * 100.0 / n_pix, 1),
        "pct_gt203": round(gt203 * 100.0 / n_pix, 1),
    }
    return clip


def single_pass_scan(video_path: Path, ffmpeg_bin: str, scene_thresh: float) -> dict:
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
    blacks = [
        {"start_sec": round(float(m.group(1)), 3), "end_sec": round(float(m.group(2)), 3), "duration_sec": round(float(m.group(3)), 3)}
        for m in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", stderr)
    ]
    raw_cuts = [float(m.group(1)) for line in stderr.splitlines() if "pts_time:" in line and "Parsed_showinfo" in line for m in [re.search(r"pts_time:([\d.]+)", line)] if m]
    cuts = []
    for t in sorted(raw_cuts):
        if not cuts or (t - cuts[-1]) >= 0.8:
            cuts.append(round(t, 3))
    lufs = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", stderr)
    peak = re.findall(r"Peak:\s*(-?[\d.]+)\s*dBFS", stderr)
    return {
        "blacks": blacks,
        "cuts_sec": cuts,
        "integrated_lufs": float(lufs[-1]) if lufs else None,
        "true_peak_dbfs": float(peak[-1]) if peak else None,
    }


def extract_strips(video_path: Path, timestamps: list[float], strips_dir: Path, ffmpeg_bin: str, tonemap: bool) -> list[dict]:
    strips_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for idx, t in enumerate(timestamps, 1):
        start_s = max(0.0, t - 1.5)
        out_png = strips_dir / f"cut_{idx:03d}_{int(t // 60):02d}m{int(t % 60):02d}s.png"
        vf = ["fps=2.5", "scale=480:-1"]
        if tonemap:
            vf.extend(["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709", "tonemap=hable", "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p"])
        vf.append("tile=8x1")
        subprocess.run([ffmpeg_bin, "-y", "-ss", f"{start_s:.3f}", "-t", "3.2", "-i", str(video_path), "-vf", ",".join(vf), "-frames:v", "1", str(out_png), "-loglevel", "error"], check=True)
        results.append({"index": idx, "cut_sec": round(t, 3), "cut_tc": fmt_ts(t), "strip_png": str(out_png.resolve())})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Export QC scanner requiring both exported video and .drp project.")
    parser.add_argument("video", help="Path to exported .mp4 or .mkv file")
    parser.add_argument("--drp", required=True, help="Required path to DaVinci Resolve .drp project file")
    parser.add_argument("--out", required=True, help="Working directory for export_qc_report.json and strips/")
    parser.add_argument("--scene-thresh", type=float, default=0.25, help="FFmpeg scene threshold (default: 0.25)")
    parser.add_argument("--skip-scan", action="store_true", help="Skip full-video blackdetect/ebur128/strip scan (only run DRP + PQ Nits)")
    parser.add_argument("--tonemap", action="store_true", help="Apply PQ->Rec.709 Hable tonemap on preview strips")
    parser.add_argument("--ffmpeg", help="Override ffmpeg binary path")
    parser.add_argument("--ffprobe", help="Override ffprobe binary path")
    args = parser.parse_args()

    video_path = Path(args.video)
    drp_path = Path(args.drp)
    if not drp_path.exists():
        raise FileNotFoundError(f"Required .drp not found: {drp_path}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = resolve_bin("ffmpeg", args.ffmpeg)
    ffprobe_bin = resolve_bin("ffprobe", args.ffprobe)

    meta = probe_media(video_path, ffprobe_bin)
    drp_clips = parse_drp(drp_path, out_dir, meta["video"]["fps"] or 24.0)
    if meta["video"].get("color_transfer") == "smpte2084" and drp_clips:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            drp_clips = list(ex.map(measure_clip_nits, [(c, video_path, ffmpeg_bin) for c in drp_clips]))

    if args.skip_scan:
        scan = {"blacks": [], "cuts_sec": [], "integrated_lufs": None, "true_peak_dbfs": None}
        strips = []
    else:
        scan = single_pass_scan(video_path, ffmpeg_bin, args.scene_thresh)
        strips = extract_strips(video_path, scan["cuts_sec"], out_dir / "strips", ffmpeg_bin, args.tonemap)

    report = {
        "metadata": meta,
        "drp": str(drp_path.resolve()),
        "loudness": {"integrated_lufs": scan["integrated_lufs"], "true_peak_dbfs": scan["true_peak_dbfs"]},
        "black_segments": scan["blacks"],
        "drp_clips": drp_clips,
        "detected_cuts_count": len(strips),
        "cuts": strips,
    }
    report_path = out_dir / "export_qc_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"QC report written -> {report_path} (drp_clips={len(drp_clips)}, cuts={len(strips)}, blacks={len(scan['blacks'])}, LUFS={scan['integrated_lufs']})")


if __name__ == "__main__":
    main()
