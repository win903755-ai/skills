#!/usr/bin/env python3
"""Analyze BGM audio to estimate BPM and bar duration for 4/4 time."""

import argparse
import json
import math
import shutil
import struct
import subprocess
import sys


def resolve_bin(name: str, override: str | None) -> str:
    if override:
        return override
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"'{name}' not found on PATH. Install {name} or pass --{name}.")
    return found


def estimate_bpm_ffmpeg(audio_path: str, ffmpeg_bin: str) -> dict:
    """Decode first 90s to 11025Hz mono PCM and estimate BPM via onset autocorrelation."""
    cmd = [
        ffmpeg_bin, "-v", "error", "-t", "90", "-i", audio_path,
        "-ac", "1", "-ar", "11025", "-f", "s16le", "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    raw = proc.stdout
    count = len(raw) // 2
    if count < 11025 * 5:
        raise ValueError("Audio too short to estimate BPM reliably.")
    samples = struct.unpack(f"<{count}h", raw[: count * 2])

    hop = 256  # ~43.066 Hz envelope rate
    env_rate = 11025.0 / hop
    energies = []
    for i in range(0, count - hop, hop):
        block = samples[i : i + hop]
        energies.append(math.sqrt(sum(s * s for s in block) / hop))

    onsets = [max(0.0, energies[i] - energies[i - 1]) for i in range(1, len(energies))]
    mean_o = sum(onsets) / max(1, len(onsets))
    onsets = [o - mean_o for o in onsets]

    # Estimate first beat offset from first strong onset peak
    peak_thresh = max(onsets) * 0.35 if onsets else 0.0
    first_beat = 0.0
    for idx, val in enumerate(onsets):
        if val >= peak_thresh:
            first_beat = round(idx / env_rate, 3)
            break

    # Search 60..160 BPM
    scores = []
    n = len(onsets)
    for bpm in range(60, 161):
        lag = int(round((60.0 / bpm) * env_rate))
        if lag <= 0 or lag >= n // 2:
            continue
        corr = sum(onsets[i] * onsets[i + lag] for i in range(n - lag))
        # Slight harmonic weighting (2x lag) stabilizes quarter-note vs half-note
        lag2 = lag * 2
        if lag2 < n:
            corr += 0.5 * sum(onsets[i] * onsets[i + lag2] for i in range(n - lag2))
        scores.append((corr, bpm))

    scores.sort(reverse=True)
    best_bpm = float(scores[0][1]) if scores else 85.0
    alt_bpm = float(scores[1][1]) if len(scores) > 1 else best_bpm
    return {
        "bpm": best_bpm,
        "alt_bpm": alt_bpm,
        "first_beat_sec": first_beat,
        "source": "auto_onset_autocorr",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze BGM BPM and 4/4 bar duration.")
    parser.add_argument("audio", nargs="?", help="Path to BGM audio file")
    parser.add_argument("--bpm", type=float, help="Manual BPM override (skips auto-detection)")
    parser.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    args = parser.parse_args()

    if args.bpm:
        bpm = args.bpm
        result = {"bpm": bpm, "alt_bpm": None, "first_beat_sec": 0.0, "source": "manual"}
    elif args.audio:
        ffmpeg_bin = resolve_bin("ffmpeg", args.ffmpeg)
        result = estimate_bpm_ffmpeg(args.audio, ffmpeg_bin)
        bpm = result["bpm"]
    else:
        print("Error: provide an audio path or --bpm.", file=sys.stderr)
        sys.exit(1)

    beat_sec = 60.0 / bpm
    bar_sec = beat_sec * 4.0
    result.update({
        "beat_sec": round(beat_sec, 4),
        "bar_sec": round(bar_sec, 4),
        "half_bar_sec": round(bar_sec / 2.0, 4),
    })
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
