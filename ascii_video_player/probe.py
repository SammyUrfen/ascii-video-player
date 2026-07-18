"""ffprobe wrapper: pull dimensions, fps, duration, and audio presence from any file.

`parse_frame_rate` is pure and unit-tested; `probe_video` shells out to ffprobe and is covered by
an ffmpeg-gated integration test (tests/test_probe.py).
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class VideoInfo:
    """Facts about the input needed to set up decode + pacing."""

    width: int
    height: int
    fps: float  # 0.0 if ffprobe could not determine it (caller falls back to a default/wall clock)
    duration_s: float | None
    has_audio: bool


def parse_frame_rate(rate: str) -> float:
    """Parse an ffprobe frame-rate field like "30000/1001" into fps (→ 29.97).

    ffprobe reports r_frame_rate / avg_frame_rate as an EXACT integer rational, not a float — NTSC
    29.97 is literally "30000/1001". Calling float() on the raw string is wrong. A missing or
    degenerate rate is reported as "0/0"; we return 0.0 so the caller can fall back (DESIGN.md §6).
    """
    rate = rate.strip()
    if "/" in rate:
        num_s, _, den_s = rate.partition("/")
        try:
            num, den = float(num_s), float(den_s)
        except ValueError:
            return 0.0
        return num / den if den else 0.0
    try:
        return float(rate)
    except ValueError:
        return 0.0


def probe_video(path: str) -> VideoInfo:
    """Run ffprobe and return the first video stream's geometry/fps plus audio presence.

    Raises ValueError if the file has no video stream, and CalledProcessError if ffprobe fails
    (e.g. unreadable file) — callers should surface, not swallow, those.
    """
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-of",
        "json",
        "-show_entries",
        "stream=codec_type,width,height,r_frame_rate,avg_frame_rate",
        "-show_entries",
        "format=duration",
        path,
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data: dict[str, Any] = json.loads(completed.stdout)

    streams: list[dict[str, Any]] = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError(f"no video stream found in {path!r}")

    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    # Prefer r_frame_rate (nominal), fall back to avg_frame_rate (better for VFR); 0.0 if neither.
    fps = parse_frame_rate(str(video.get("r_frame_rate", "0/0")))
    if fps <= 0.0:
        fps = parse_frame_rate(str(video.get("avg_frame_rate", "0/0")))

    dur_raw = data.get("format", {}).get("duration")
    duration = float(dur_raw) if dur_raw not in (None, "N/A") else None

    return VideoInfo(
        width=int(video["width"]),
        height=int(video["height"]),
        fps=fps,
        duration_s=duration,
        has_audio=has_audio,
    )
