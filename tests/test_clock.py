"""Unit tests for the pacing/drop math and the monotonic master clock."""

from __future__ import annotations

from ascii_video_player import clock


def test_target_frame_floors() -> None:
    assert clock.target_frame(0.0, 30.0) == 0
    assert clock.target_frame(1.0, 30.0) == 30
    assert clock.target_frame(1.049, 30.0) == 31


def test_target_frame_guards_zero_fps() -> None:
    assert clock.target_frame(5.0, 0.0) == 0


def test_seconds_until() -> None:
    assert clock.seconds_until(30, 30.0) == 1.0
    assert clock.seconds_until(15, 0.0) == 0.0


def test_monotonic_clock_starts_near_zero() -> None:
    clk = clock.MonotonicClock()
    clk.start()
    assert 0.0 <= clk.elapsed() < 0.5


def test_monotonic_clock_offset_shifts_timeline() -> None:
    clk = clock.MonotonicClock(offset=5.0)
    clk.start()
    assert 5.0 <= clk.elapsed() < 5.5


def test_monotonic_clock_satisfies_protocol() -> None:
    assert isinstance(clock.MonotonicClock(), clock.SyncClock)
