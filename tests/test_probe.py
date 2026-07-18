"""Unit tests for frame-rate parsing and an ffmpeg-gated probe integration test."""

from __future__ import annotations

import shutil

import pytest

from ascii_video_player import probe

requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def test_parse_frame_rate_rational() -> None:
    assert abs(probe.parse_frame_rate("30000/1001") - 29.970) < 1e-3
    assert probe.parse_frame_rate("30/1") == 30.0
    assert probe.parse_frame_rate("25") == 25.0


def test_parse_frame_rate_degenerate() -> None:
    assert probe.parse_frame_rate("0/0") == 0.0
    assert probe.parse_frame_rate("N/A") == 0.0
    assert probe.parse_frame_rate("") == 0.0


@requires_ffmpeg
def test_probe_video_no_audio(sample_video: str) -> None:
    info = probe.probe_video(sample_video)
    assert info.width == 64
    assert info.height == 48
    assert abs(info.fps - 10.0) < 0.5
    assert info.has_audio is False
    assert info.duration_s is not None and info.duration_s > 0.5


@requires_ffmpeg
def test_probe_video_detects_audio(sample_video_with_audio: str) -> None:
    info = probe.probe_video(sample_video_with_audio)
    assert info.has_audio is True
