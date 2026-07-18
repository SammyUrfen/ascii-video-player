"""Unit tests for the 8-bit DSP and audio argv builders."""

from __future__ import annotations

import numpy as np
import pytest

from ascii_video_player import audio


def test_bitcrush_preserves_length() -> None:
    x = np.linspace(-1.0, 1.0, 100, dtype=np.float32)
    out = audio.bitcrush(x, bits=4, hold=4)
    assert out.shape == x.shape  # length-preserving is the whole point (no desync)


def test_bitcrush_quantizes_to_levels() -> None:
    x = np.linspace(-1.0, 1.0, 257, dtype=np.float32)
    out = audio.bitcrush(x, bits=4, hold=1)
    # 4 bits → step size 1/(2**4/2) = 0.125; every value must be a multiple.
    steps = np.round(out / 0.125)
    assert np.allclose(out, steps * 0.125, atol=1e-6)
    assert out.min() >= -1.0 and out.max() <= 1.0


def test_bitcrush_sample_and_hold_repeats() -> None:
    x = np.linspace(-1.0, 1.0, 16, dtype=np.float32)
    out = audio.bitcrush(x, bits=8, hold=4)
    assert out[0] == out[1] == out[2] == out[3]
    assert out[4] == out[5]  # next held block


def test_bitcrush_rejects_bad_params() -> None:
    x = np.zeros(8, dtype=np.float32)
    with pytest.raises(ValueError):
        audio.bitcrush(x, bits=0, hold=1)
    with pytest.raises(ValueError):
        audio.bitcrush(x, bits=8, hold=0)


def test_retro_af_filter_uses_full_wet_mix() -> None:
    f = audio.retro_af_filter(bits=6, hold=8, sample_rate=44100)
    assert "acrusher=bits=6:samples=8" in f
    assert "mix=1" in f  # default 0.5 would sound too subtle
    assert "mode=log" in f
    assert "aresample=44100" in f


def test_build_ffplay_cmd_shapes() -> None:
    base = audio.build_ffplay_cmd("clip.mp4")
    assert base[0] == "ffplay"
    assert "-nodisp" in base and "-vn" in base and "-autoexit" in base
    assert base[-1] == "clip.mp4"
    with_filter = audio.build_ffplay_cmd("clip.mp4", retro_filter="acrusher=bits=6")
    assert "-af" in with_filter


def test_ffplay_audio_lifecycle_safe_without_start() -> None:
    """pause/resume/stop on a never-started backend are no-ops, not crashes — teardown reaches this
    path when audio is off or the file has no stream; stop() must be idempotent (double-stop)."""
    a = audio.FFplayAudio("nonexistent.mp4")
    a.pause()
    a.resume()
    a.stop()
    a.stop()
