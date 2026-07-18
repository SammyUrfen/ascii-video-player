"""Playback timeline: the SyncClock seam and the frame-drop math.

Both the clock and `target_frame` are trivial and pure (tests/test_clock.py). The important design
rule they encode: video is PACED against a monotonic/audio clock and DROPS frames to stay aligned —
it never `sleep(1/fps)`s, which drifts every frame by the render cost (DESIGN.md §4).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class SyncClock(Protocol):
    """The master timeline video chases. Tier-1 is monotonic; Tier-2 is the audio DAC clock."""

    def start(self) -> None:
        """Latch the zero-point. Call once, immediately before the render loop."""

    def elapsed(self) -> float:
        """Seconds elapsed on the master timeline since start()."""


@dataclass
class MonotonicClock:
    """Wall-clock master (Tier-1 / no-audio fallback).

    `offset` shifts the zero-point: with a Tier-1 ffplay backend, set it to the measured audio
    start-up delay so video doesn't lead the sound for the whole clip (DESIGN.md §4). A *constant*
    offset is imperceptible; only drift is.
    """

    offset: float = 0.0
    _t0: float = field(default=0.0, init=False)

    def start(self) -> None:
        self._t0 = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self._t0 + self.offset


def target_frame(elapsed: float, fps: float) -> int:
    """Index of the frame that SHOULD be on screen at `elapsed` seconds. Floor, 0-based."""
    if fps <= 0.0:
        return 0
    return int(elapsed * fps)


def seconds_until(frame_index: int, fps: float) -> float:
    """Wall seconds from t0 at which `frame_index` becomes due (for sleeping when ahead)."""
    if fps <= 0.0:
        return 0.0
    return frame_index / fps
