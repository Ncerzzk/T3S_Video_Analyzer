"""Estimate racket contacts from the T3S game audio in a recording."""

import argparse
import subprocess
from pathlib import Path

import numpy as np


SAMPLE_RATE = 22_050
HOP = 110
CHANNELS = 2
SAMPLE_BYTES = CHANNELS * np.dtype("<i2").itemsize
BLOCK = HOP * 6000
OVERLAP = HOP * 16
FFT_SIZE = 1024
FREQUENCIES = np.fft.rfftfreq(FFT_SIZE, 1 / SAMPLE_RATE)
BAND_EDGES = np.geomspace(190, 10_300, 25)
FILTERBANK = (
    (FREQUENCIES >= BAND_EDGES[:-1, None]) & (FREQUENCIES < BAND_EDGES[1:, None])
).astype(np.float32)

# Centered log band powers from a visually identified T3S racket impact.
RACKET_ATTACK = np.array([
    -.8340, -.8360, -.7260, -.5439, -.5711, -.4252, .4279, .3045,
    2.0193, 2.1475, 1.2004, .9550, 1.0416, .5132, -.3394, -.5440,
    -.2252, -.2111, -.6006, -.7120, -.7476, -.5479, -.2453, -.5000,
], dtype=np.float32)
ATTACK_OFFSETS = np.arange(round(-.008 * SAMPLE_RATE), round(.025 * SAMPLE_RATE))
ATTACK_WINDOW = np.hanning(len(ATTACK_OFFSETS))


def match_racket_attacks(raw: bytes) -> np.ndarray:
    samples = np.frombuffer(raw, dtype="<i2").reshape(-1, CHANNELS).astype(np.float32) / 32768
    usable = (len(samples) - 1) // HOP * HOP
    if usable < 3 * HOP:
        return np.empty(0, dtype=np.int64)

    # The first difference emphasizes the sharp attack over low-frequency voice and music.
    difference = np.diff(samples[:usable + 1], axis=0).reshape(-1, HOP, CHANNELS)
    rms = np.sqrt(np.mean(difference**2, axis=(1, 2)))
    radius = 6
    neighborhood = np.lib.stride_tricks.sliding_window_view(np.pad(rms, radius), 2 * radius + 1)
    peaks = np.flatnonzero(
        (rms[1:-1] > rms[:-2]) & (rms[1:-1] >= rms[2:]) & (rms[1:-1] >= 10**(-55 / 20))
    ) + 1
    peaks = peaks[rms[peaks] >= neighborhood[peaks].max(axis=1)] * HOP
    if not peaks.size:
        return peaks

    positions = np.clip(peaks[:, None] + ATTACK_OFFSETS, 0, len(samples) - 1)
    frames = samples[positions] * ATTACK_WINDOW[None, :, None]
    power = np.mean(np.abs(np.fft.rfft(frames, FFT_SIZE, axis=1))**2, axis=2)
    bands = power @ FILTERBANK.T
    features = np.log10(bands / (bands.sum(axis=1, keepdims=True) + 1e-12) + .0005)
    features -= features.mean(axis=1, keepdims=True)
    distances = np.linalg.norm(features - RACKET_ATTACK, axis=1)
    return peaks[distances < 1.8]


def racket_hit_times(source: Path, ffmpeg: str = "ffmpeg") -> list[float] | None:
    """Return source-relative hit times, or None when the audio could not be analyzed."""
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(source),
        "-map", "0:a:0", "-vn", "-af", f"aresample={SAMPLE_RATE}:async=1:first_pts=0",
        "-ac", str(CHANNELS), "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]
    hits = []
    offset = 0
    audible = False
    overlap_bytes = OVERLAP * SAMPLE_BYTES
    previous = bytes(overlap_bytes)
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as decoder:
        try:
            chunk = decoder.stdout.read(BLOCK * SAMPLE_BYTES)
            while chunk:
                if len(chunk) % SAMPLE_BYTES:
                    return None
                following = decoder.stdout.read(BLOCK * SAMPLE_BYTES)
                count = len(chunk) // SAMPLE_BYTES
                audible = audible or bool(np.any(np.abs(np.frombuffer(chunk, dtype="<i2").astype(np.int32)) > 58))
                extended = previous + chunk + following[:overlap_bytes]
                for hit in match_racket_attacks(extended):
                    if OVERLAP <= hit < OVERLAP + count:
                        hits.append((offset + int(hit) - OVERLAP) / SAMPLE_RATE)
                offset += count
                previous = (previous + chunk)[-overlap_bytes:]
                chunk = following
        except BaseException:
            decoder.kill()
            raise
        if decoder.wait() or not audible:
            return None
    return hits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按 T3S 录屏音轨估算单个视频的板数。")
    parser.add_argument("video", type=Path)
    args = parser.parse_args()
    hits = racket_hit_times(args.video)
    if hits is None:
        parser.exit(1, "没有可用音轨，无法统计板数。\n")
    print(f"{len(hits)} 板")
