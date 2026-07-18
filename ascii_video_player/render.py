"""Frame → terminal bytes. Geometry, luminance, the ASCII ramp, and the half-block composer.

All functions here are pure and unit-tested (tests/test_render.py). The color/half-block row
builders currently loop per cell for clarity and correctness; PLAN.md Phase 7 covers vectorizing
them and adding delta-SGR — do that only after profiling shows the terminal write is the limiter.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from ascii_video_player.config import ColorMode, RenderMode
from ascii_video_player.constants import (
    CELL_ASPECT,
    CLEAR_TO_EOL,
    CURSOR_HOME,
    DEFAULT_MAX_COLS,
    LUMA_B,
    LUMA_G,
    LUMA_R,
    RESET_SGR,
    UPPER_HALF_BLOCK,
)

_HALF_BLOCK_BYTES = UPPER_HALF_BLOCK.encode()


@dataclass(frozen=True)
class Geometry:
    """Result of fitting a video into the terminal.

    pix_w/pix_h: the pixel canvas to ask ffmpeg to scale to.
    cell_cols/cell_rows: the character grid actually drawn (cell_rows = pix_h // px-per-cell).
    """

    pix_w: int
    pix_h: int
    cell_cols: int
    cell_rows: int


def compute_geometry(
    term_cols: int,
    term_rows: int,
    video_w: int,
    video_h: int,
    mode: RenderMode,
    max_cols: int = DEFAULT_MAX_COLS,
    cell_aspect: float = CELL_ASPECT,
) -> Geometry:
    """Fit the video into the cell grid, preserving aspect and correcting the ~2:1 cell shape.

    Half-block samples 2 px vertically per cell, so a cell is effectively square and no vertical
    squash correction is needed beyond pairing. ASCII samples 1 px/cell onto a 2:1-tall cell, so it
    must sample half as many rows or the image looks stretched (DESIGN.md §3a). Both cases fall out
    of the single relation  cell_cols : (cell_rows * cell_aspect) == video_w : video_h.
    """
    px_per_cell = 2 if mode is RenderMode.HALF_BLOCK else 1
    cols_cap = max(1, min(term_cols, max_cols))
    rows_cap = max(1, term_rows)
    aspect = video_w / video_h if video_h else 1.0

    cell_cols = cols_cap
    cell_rows = max(1, round(cell_cols / aspect / cell_aspect))
    if cell_rows > rows_cap:
        cell_rows = rows_cap
        cell_cols = max(1, min(cols_cap, round(cell_rows * cell_aspect * aspect)))

    return Geometry(
        pix_w=cell_cols,
        pix_h=cell_rows * px_per_cell,
        cell_cols=cell_cols,
        cell_rows=cell_rows,
    )


def luminance(rgb: NDArray[np.uint8]) -> NDArray[np.float64]:
    """Rec. 601 luma of an (H, W, 3) uint8 frame → (H, W) float64 in [0, 255]."""
    out: NDArray[np.float64] = rgb[..., 0] * LUMA_R + rgb[..., 1] * LUMA_G + rgb[..., 2] * LUMA_B
    return out


def ramp_indices(rgb: NDArray[np.uint8], ramp_len: int) -> NDArray[np.intp]:
    """Map each pixel's luminance to a ramp index in [0, ramp_len-1]."""
    lum = luminance(rgb)
    idx: NDArray[np.intp] = np.clip((lum / 256.0 * ramp_len).astype(np.intp), 0, ramp_len - 1)
    return idx


def ansi256_index(r: int, g: int, b: int) -> int:
    """Map an 8-bit RGB triple to the xterm 256-color palette index (16–255)."""
    if r == g == b:
        if r < 8:
            return 16
        if r > 248:
            return 231
        return 232 + round((r - 8) / 247 * 23)
    return 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)


def sgr_fg(r: int, g: int, b: int, color_mode: ColorMode) -> bytes:
    """Foreground-color SGR for one cell (empty in MONO)."""
    if color_mode is ColorMode.TRUECOLOR:
        return f"\x1b[38;2;{r};{g};{b}m".encode()
    if color_mode is ColorMode.ANSI256:
        return f"\x1b[38;5;{ansi256_index(r, g, b)}m".encode()
    return b""


def sgr_fg_bg(fr: int, fg: int, fb: int, br: int, bg: int, bb: int, color_mode: ColorMode) -> bytes:
    """Combined fg+bg SGR (one escape, fewer bytes) for a half-block cell (empty in MONO)."""
    if color_mode is ColorMode.TRUECOLOR:
        return f"\x1b[38;2;{fr};{fg};{fb};48;2;{br};{bg};{bb}m".encode()
    if color_mode is ColorMode.ANSI256:
        return f"\x1b[38;5;{ansi256_index(fr, fg, fb)};48;5;{ansi256_index(br, bg, bb)}m".encode()
    return b""


def apply_gamma(rgb: NDArray[np.uint8], gamma: float) -> NDArray[np.uint8]:
    """Brighten/darken a frame via a gamma LUT (gamma < 1 brightens; 1.0 is identity).

    Applied once per frame before rendering, so it lifts BOTH the emitted color and (via luminance)
    the ramp density — the fix for colored ASCII reading too dark on a dark terminal background
    (DESIGN.md §3a). A 256-entry lookup keeps it O(pixels) with no per-pixel pow.
    """
    if gamma == 1.0:
        return rgb
    scale = np.linspace(0.0, 1.0, 256, dtype=np.float64)
    lut = np.clip(np.power(scale, gamma) * 255.0, 0, 255).round().astype(np.uint8)
    out: NDArray[np.uint8] = lut[rgb]
    return out


def _contrast_ink(r: int, g: int, b: int) -> tuple[int, int, int]:
    """A shade of (r, g, b) pushed toward white (dark cells) or black (light cells) so a glyph stays
    legible on a same-color background. Keeps colored-background ASCII reading as characters — not a
    solid fill block — because the glyph always contrasts its cell."""
    _f = 0.55  # how far to push toward the contrasting extreme
    if r * LUMA_R + g * LUMA_G + b * LUMA_B < 128.0:
        return (round(r + (255 - r) * _f), round(g + (255 - g) * _f), round(b + (255 - b) * _f))
    return (round(r * (1 - _f)), round(g * (1 - _f)), round(b * (1 - _f)))


def ascii_rows(
    rgb: NDArray[np.uint8], ramp: str, color_mode: ColorMode, cell_background: bool = False
) -> list[bytes]:
    """Render an (H, W, 3) frame to one bytes per text row using the luminance ramp.

    With cell_background set (color modes only), each cell also paints its background with the pixel
    color and draws the glyph in a contrasting shade — so a sparse glyph can't wash out to the dark
    terminal background, which is what made colored ASCII look too dim (DESIGN.md §3a). Ignored in
    MONO (there is no color to fill with)."""
    idx = ramp_indices(rgb, len(ramp))
    ramp_bytes = [c.encode() for c in ramp]
    height, width = idx.shape
    rows: list[bytes] = []
    if color_mode is ColorMode.MONO:
        for y in range(height):
            rows.append(b"".join(ramp_bytes[i] for i in idx[y]))
        return rows
    for y in range(height):
        parts = bytearray()
        row = rgb[y]
        row_idx = idx[y]
        for x in range(width):
            r, g, b = int(row[x, 0]), int(row[x, 1]), int(row[x, 2])
            if cell_background:
                ir, ig, ib = _contrast_ink(r, g, b)
                parts += sgr_fg_bg(ir, ig, ib, r, g, b, color_mode)
            else:
                parts += sgr_fg(r, g, b, color_mode)
            parts += ramp_bytes[int(row_idx[x])]
        rows.append(bytes(parts))
    return rows


def halfblock_rows(rgb: NDArray[np.uint8], color_mode: ColorMode) -> list[bytes]:
    """Render an (2*rows, W, 3) frame to half-block rows (fg=top px, bg=bottom px)."""
    if rgb.shape[0] % 2:
        rgb = rgb[:-1]  # drop an unpaired final scanline
    top = rgb[0::2]
    bottom = rgb[1::2]
    cell_rows, width = top.shape[0], top.shape[1]
    rows: list[bytes] = []
    for y in range(cell_rows):
        parts = bytearray()
        t = top[y]
        b = bottom[y]
        for x in range(width):
            parts += sgr_fg_bg(
                int(t[x, 0]),
                int(t[x, 1]),
                int(t[x, 2]),
                int(b[x, 0]),
                int(b[x, 1]),
                int(b[x, 2]),
                color_mode,
            )
            parts += _HALF_BLOCK_BYTES
        rows.append(bytes(parts))
    return rows


def compose_frame(
    rgb: NDArray[np.uint8],
    mode: RenderMode,
    color_mode: ColorMode,
    ramp: str,
    gamma: float = 1.0,
    cell_background: bool = False,
) -> bytes:
    """Assemble a full, directly-writable frame: home + rows + SGR reset. One bytes → one write().

    Cursor is homed (NOT screen-cleared) so the frame overwrites in place — no per-frame flicker
    (DESIGN.md §3c).

    Each row ends with RESET_SGR *before* CLEAR_TO_EOL, and the reset must come first: on terminals
    that do background-color-erase (kitty, konsole) `\\x1b[K` paints the un-drawn right margin with
    the *currently active* background. In half-block mode that background is the last cell's
    bottom-pixel color, so erasing while it is still set smears a dark band across the letterbox
    margin to the screen edge on any row whose rightmost cell is dark (the reported artifact).
    Resetting first makes the erased margin the terminal's own default background instead.

    `gamma` (<1 brightens) and `cell_background` (colored-cell ASCII) counter colored output reading
    too dark on a dark terminal; both are no-ops in MONO / at gamma 1.0.
    """
    if gamma != 1.0:
        rgb = apply_gamma(rgb, gamma)
    if mode is RenderMode.HALF_BLOCK:
        rows = halfblock_rows(rgb, color_mode)
    else:
        rows = ascii_rows(rgb, ramp, color_mode, cell_background)
    reset = RESET_SGR.encode()
    clear_eol = CLEAR_TO_EOL.encode()
    line_end = reset + clear_eol + b"\r\n"  # reset BEFORE erase — see docstring
    body = line_end.join(rows)
    return CURSOR_HOME.encode() + body + reset + clear_eol
