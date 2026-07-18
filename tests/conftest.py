"""Shared fixtures: tiny ffmpeg-generated clips so integration tests need no assets."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

HAVE_FFMPEG = shutil.which("ffmpeg") is not None
requires_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg not on PATH")


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A 1 s, 64x48, 10 fps testsrc clip with NO audio stream."""
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not on PATH")
    out: Path = tmp_path_factory.mktemp("media") / "video.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=10:duration=1",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
    )
    return str(out)


@pytest.fixture(scope="session")
def sample_video_with_audio(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Same clip but muxed with a 440 Hz sine — exercises audio-stream detection."""
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not on PATH")
    out: Path = tmp_path_factory.mktemp("media") / "av.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=10:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-pix_fmt",
            "yuv420p",
            "-shortest",
            str(out),
        ],
        check=True,
    )
    return str(out)
