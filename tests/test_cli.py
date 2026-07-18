"""Unit tests for argument parsing → PlayerConfig mapping."""

from __future__ import annotations

from ascii_video_player import cli
from ascii_video_player.config import ColorMode, RenderMode
from ascii_video_player.constants import RAMP_LONG, RAMP_SHORT


def _config(argv: list[str]):  # type: ignore[no-untyped-def]
    return cli.config_from_args(cli.build_parser().parse_args(argv))


def test_defaults() -> None:
    cfg = _config(["clip.mp4"])
    assert cfg.path == "clip.mp4"
    assert cfg.render_mode is RenderMode.ASCII
    assert cfg.color_mode is ColorMode.TRUECOLOR
    assert cfg.ramp == RAMP_SHORT
    assert cfg.cell_background is False
    assert cfg.gamma == 1.0
    assert cfg.audio is True
    assert cfg.target_fps is None


def test_overrides() -> None:
    cfg = _config(
        [
            "clip.mp4",
            "--mode",
            "half-block",
            "--color",
            "mono",
            "--ramp",
            "long",
            "--fps",
            "24",
            "--no-audio",
            "--retro",
            "--loop",
            "--cell-bg",
            "--gamma",
            "0.8",
            "--max-cols",
            "120",
        ]
    )
    assert cfg.render_mode is RenderMode.HALF_BLOCK
    assert cfg.color_mode is ColorMode.MONO
    assert cfg.ramp == RAMP_LONG
    assert cfg.target_fps == 24.0
    assert cfg.audio is False
    assert cfg.retro_audio is True
    assert cfg.loop is True
    assert cfg.cell_background is True
    assert cfg.gamma == 0.8
    assert cfg.max_cols == 120
