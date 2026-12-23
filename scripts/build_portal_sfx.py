"""Trim and normalize a Flow Music WAV clip into a compact portal sound effect MP3."""

from __future__ import annotations

import argparse
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np


def detect_burst_start(wav_path: Path, duration: float = 2.4) -> tuple[float, float]:
    """Return (start_sec, total_sec) using 50ms RMS energy envelope."""
    with wave.open(str(wav_path), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if sampwidth == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)

    total_sec = len(samples) / float(framerate)
    win_size = max(1, int(round(framerate * 0.05)))
    usable = (len(samples) // win_size) * win_size
    if usable == 0:
        return 0.0, total_sec

    windows = samples[:usable].reshape(-1, win_size)
    rms = np.sqrt(np.mean(windows * windows, axis=1))
    peak = float(np.max(rms))
    if peak <= 1e-6:
        return 0.0, total_sec

    hits = np.flatnonzero(rms >= 0.25 * peak)
    first_idx = int(hits[0]) if hits.size else 0
    start = max(0.0, first_idx * 0.05 - 0.10)
    if total_sec > duration and start + duration > total_sec:
        start = max(0.0, total_sec - duration)
    return start, total_sec


def build_portal_sfx(src_wav: Path, out_mp3: Path, duration: float = 2.4) -> tuple[float, float, int]:
    """Find energetic onset, apply fade + loudnorm, and encode 112k stereo MP3."""
    start, total_sec = detect_burst_start(src_wav, duration=duration)
    actual_dur = min(duration, max(0.5, total_sec - start))
    fade_out_start = max(0.2, actual_dur - 0.7)

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    filter_chain = (
        f"afade=t=in:st=0:d=0.05,"
        f"afade=t=out:st={fade_out_start:.3f}:d=0.7,"
        "loudnorm=I=-16:TP=-1.5"
    )
    cmd = [
        ffmpeg_exe,
        "-y",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{actual_dur:.3f}",
        "-i",
        str(src_wav),
        "-af",
        filter_chain,
        "-ar",
        "44100",
        "-ac",
        "2",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "112k",
        str(out_mp3),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return start, actual_dur, out_mp3.stat().st_size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True, help="Source WAV file path")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "dafeiyu_lite" / "web_assets" / "portal_whoosh.mp3",
        help="Output MP3 path",
    )
    parser.add_argument("--duration", type=float, default=2.4, help="Clip duration in seconds")
    args = parser.parse_args()

    start, dur, size_bytes = build_portal_sfx(args.src, args.out, duration=args.duration)
    print(f"start={start:.3f}s duration={dur:.3f}s out={args.out} size={size_bytes}B ({size_bytes / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
