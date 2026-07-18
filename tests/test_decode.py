"""Tests for the ffmpeg command builder, the partial-read loop, and ffmpeg-gated decode."""

from __future__ import annotations

import io
import shutil

import numpy as np
import pytest

from ascii_video_player import decode

requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def test_build_ffmpeg_cmd_basic() -> None:
    cmd = decode.build_ffmpeg_cmd("in.mp4", 32, 24)
    assert "scale=32:24:flags=area" in cmd
    assert "-an" in cmd
    assert "rgb24" in cmd
    assert cmd[-1] == "-"
    assert "-ss" not in cmd  # no seek by default


def test_build_ffmpeg_cmd_forces_cfr_and_seek() -> None:
    cmd = decode.build_ffmpeg_cmd("in.mp4", 32, 24, target_fps=10, start_s=2.0)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("fps=10,")  # CFR applied before scaling
    assert "-ss" in cmd
    assert cmd[cmd.index("-ss") + 1] == "2.000"


class _DripStream(io.RawIOBase):
    """A stream that hands back one byte per read() — proves read_exact reassembles frames."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:  # type: ignore[override]
        if self._pos >= len(self._data):
            return b""
        chunk = self._data[self._pos : self._pos + 1]
        self._pos += 1
        return chunk


def test_read_exact_reassembles_partial_reads() -> None:
    stream = _DripStream(b"abcdef")
    assert decode.read_exact(stream, 3) == b"abc"  # type: ignore[arg-type]
    assert decode.read_exact(stream, 3) == b"def"  # type: ignore[arg-type]
    assert decode.read_exact(stream, 3) is None  # clean EOF


def test_read_exact_none_on_truncated_tail() -> None:
    stream = io.BytesIO(b"ab")
    assert decode.read_exact(stream, 4) is None


@requires_ffmpeg
def test_iter_frames_yields_correct_shape(sample_video: str) -> None:
    frames = list(decode.iter_frames(sample_video, 32, 24))
    assert len(frames) >= 8  # ~10 frames for a 1 s / 10 fps clip (allow slack)
    first = frames[0]
    assert first.shape == (24, 32, 3)
    assert first.dtype == np.uint8


@requires_ffmpeg
def test_start_producer_terminates_with_sentinel(sample_video: str) -> None:
    handle = decode.start_producer(sample_video, 16, 12)
    count = 0
    while True:
        item = handle.queue.get(timeout=10)
        if item is None:
            break
        count += 1
    handle.thread.join(timeout=5)
    assert count >= 8
