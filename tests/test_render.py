"""Unit tests for the pure rendering pipeline."""

from __future__ import annotations

import numpy as np

from ascii_video_player import render
from ascii_video_player.config import ColorMode, RenderMode
from ascii_video_player.constants import (
    CLEAR_TO_EOL,
    CURSOR_HOME,
    RESET_SGR,
    UPPER_HALF_BLOCK,
)


def _px(data: list) -> np.ndarray:
    """Build an (H, W, 3) uint8 frame from a nested list of RGB rows."""
    return np.array(data, dtype=np.uint8)


def test_luminance_endpoints() -> None:
    frame = _px([[[0, 0, 0], [255, 255, 255]]])
    lum = render.luminance(frame)
    assert lum.shape == (1, 2)
    assert lum[0, 0] == 0.0
    assert lum[0, 1] == 255.0


def test_luminance_pure_red() -> None:
    lum = render.luminance(_px([[[255, 0, 0]]]))
    assert abs(lum[0, 0] - 76.245) < 1e-3


def test_ramp_indices_span() -> None:
    frame = _px([[[0, 0, 0], [255, 255, 255]]])
    idx = render.ramp_indices(frame, 10)
    assert idx[0, 0] == 0
    assert idx[0, 1] == 9


def test_compute_geometry_halfblock_preserves_aspect() -> None:
    g = render.compute_geometry(100, 50, 1920, 1080, RenderMode.HALF_BLOCK)
    assert g.cell_cols <= 100
    assert g.cell_rows <= 50
    assert g.pix_w == g.cell_cols
    assert g.pix_h == g.cell_rows * 2  # 2 px/cell vertically
    # displayed aspect = cols : (rows * cell_aspect=2) should track 16:9
    displayed = g.cell_cols / (g.cell_rows * 2)
    assert abs(displayed - 16 / 9) < 0.1


def test_compute_geometry_ascii_is_one_px_per_cell() -> None:
    g = render.compute_geometry(100, 50, 1920, 1080, RenderMode.ASCII)
    assert g.pix_h == g.cell_rows  # 1 px/cell


def test_compute_geometry_respects_max_cols() -> None:
    g = render.compute_geometry(500, 500, 1920, 1080, RenderMode.HALF_BLOCK, max_cols=240)
    assert g.cell_cols <= 240


def test_ansi256_index_known_values() -> None:
    assert render.ansi256_index(0, 0, 0) == 16
    assert render.ansi256_index(255, 255, 255) == 231
    assert render.ansi256_index(255, 0, 0) == 196


def test_sgr_fg_modes() -> None:
    assert render.sgr_fg(255, 0, 0, ColorMode.TRUECOLOR) == b"\x1b[38;2;255;0;0m"
    assert render.sgr_fg(255, 0, 0, ColorMode.ANSI256) == b"\x1b[38;5;196m"
    assert render.sgr_fg(255, 0, 0, ColorMode.MONO) == b""


def test_sgr_fg_bg_truecolor() -> None:
    out = render.sgr_fg_bg(255, 0, 0, 0, 0, 255, ColorMode.TRUECOLOR)
    assert out == b"\x1b[38;2;255;0;0;48;2;0;0;255m"


def test_ascii_rows_mono() -> None:
    frame = _px([[[0, 0, 0], [255, 255, 255]]])
    rows = render.ascii_rows(frame, " .:-=+*#%@", ColorMode.MONO)
    assert rows == [b" @"]


def test_ascii_rows_color_prefixes_sgr() -> None:
    frame = _px([[[255, 255, 255]]])
    rows = render.ascii_rows(frame, " .:-=+*#%@", ColorMode.TRUECOLOR)
    assert rows[0] == b"\x1b[38;2;255;255;255m@"


def test_halfblock_rows_pairs_top_and_bottom() -> None:
    frame = _px([[[255, 0, 0]], [[0, 0, 255]]])  # (2, 1, 3): top red, bottom blue
    rows = render.halfblock_rows(frame, ColorMode.TRUECOLOR)
    expected = b"\x1b[38;2;255;0;0;48;2;0;0;255m" + UPPER_HALF_BLOCK.encode()
    assert rows == [expected]


def test_compose_frame_structure() -> None:
    frame = _px([[[0, 0, 0], [255, 255, 255]]])
    out = render.compose_frame(frame, RenderMode.ASCII, ColorMode.MONO, " .:-=+*#%@")
    assert out.startswith(CURSOR_HOME.encode())
    # RESET must precede the final CLEAR_TO_EOL so the erased margin uses the default background,
    # not a leftover cell color (the dark-band artifact on background-color-erase terminals).
    assert out.endswith(RESET_SGR.encode() + CLEAR_TO_EOL.encode())


def test_compose_frame_never_erases_while_colored() -> None:
    """Every \\x1b[K must be immediately preceded by \\x1b[0m: erasing while a background SGR is
    still active smears the last cell's color across the right margin (kitty/konsole BCE)."""
    # A half-block frame whose rightmost column is black — the worst case for the margin smear.
    frame = _px([[[255, 255, 255], [0, 0, 0]], [[255, 255, 255], [0, 0, 0]]])  # (2, 2, 3)
    out = render.compose_frame(frame, RenderMode.HALF_BLOCK, ColorMode.TRUECOLOR, "")
    reset = RESET_SGR.encode()
    clear = CLEAR_TO_EOL.encode()
    idx = out.find(clear)
    while idx != -1:
        assert out[idx - len(reset) : idx] == reset, "CLEAR_TO_EOL not preceded by RESET_SGR"
        idx = out.find(clear, idx + 1)


def test_apply_gamma_identity_and_brighten() -> None:
    frame = _px([[[10, 128, 250]]])
    assert np.array_equal(render.apply_gamma(frame, 1.0), frame)  # 1.0 is identity
    bright = render.apply_gamma(frame, 0.5)  # gamma < 1 brightens every channel
    assert np.all(bright >= frame)
    assert int(bright[0, 0, 0]) > 10  # the darkest channel is lifted the most


def test_ascii_rows_cell_background_paints_pixel_color() -> None:
    frame = _px([[[200, 50, 50]]])
    fg_only = render.ascii_rows(frame, " .:-=+*#%@", ColorMode.TRUECOLOR, cell_background=False)
    with_bg = render.ascii_rows(frame, " .:-=+*#%@", ColorMode.TRUECOLOR, cell_background=True)
    assert b"48;2;200;50;50" in with_bg[0]  # background painted with the exact pixel color
    assert b"48;2;" not in fg_only[0]  # foreground-only emits no background SGR
    assert b"48;2;" not in b"".join(
        render.ascii_rows(frame, " .:-=+*#%@", ColorMode.MONO, cell_background=True)
    )  # MONO ignores cell_background
