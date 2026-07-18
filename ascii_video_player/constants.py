"""Named constants: ANSI/VT100 escape sequences, luminance weights, character ramps.

Everything here is a frozen contract referenced by name across the package and in PLAN.md.
Do not inline these values elsewhere; import them. WHY-comments justify each non-obvious number.
"""

from __future__ import annotations

# --- ANSI / VT100 escape sequences ----------------------------------------------------------
# We use the SEMICOLON SGR form (e.g. "38;2;r;g;b"), NOT the colon form, because some emulators
# only accept semicolons for truecolor (DESIGN.md §3a).
ESC: str = "\x1b"
CSI: str = "\x1b["
CURSOR_HOME: str = "\x1b[H"  # move to row1/col1 WITHOUT clearing — overwrite-in-place per frame
CLEAR_SCREEN: str = "\x1b[2J"  # full clear — used ONCE at startup, NEVER per frame (flicker bug)
CLEAR_TO_EOL: str = "\x1b[K"  # erase to end of line — kills ghost glyphs when a row shrinks
HIDE_CURSOR: str = "\x1b[?25l"
SHOW_CURSOR: str = "\x1b[?25h"
ENTER_ALT_SCREEN: str = "\x1b[?1049h"  # 1049 also saves/restores scrollback → clean exit
LEAVE_ALT_SCREEN: str = "\x1b[?1049l"
RESET_SGR: str = "\x1b[0m"

# U+2580 UPPER HALF BLOCK. In half-block mode: foreground color = TOP pixel, background = BOTTOM
# pixel → two vertically-stacked pixels per character cell (DESIGN.md §3a). Portable everywhere a
# box-drawing font is present; quarter-blocks/sextants are deliberately avoided (spotty support).
UPPER_HALF_BLOCK: str = "▀"

# --- Luminance (Rec. 601): L = 0.299R + 0.587G + 0.114B (DESIGN.md §3a) ----------------------
LUMA_R: float = 0.299
LUMA_G: float = 0.587
LUMA_B: float = 0.114

# --- Character ramps, dark -> light ---------------------------------------------------------
# 10-level classic ramp. Leading space is intentional (pure black -> blank cell).
RAMP_SHORT: str = " .:-=+*#%@"
# ~70-level Paul Bourke ramp for finer tonal gradation in the ASCII mode.
RAMP_LONG: str = " .'`^\",:;Il!i><~+_-?][}{1)(|/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$"
DEFAULT_RAMP: str = RAMP_SHORT

# --- Geometry -------------------------------------------------------------------------------
# Terminal character cells are ~twice as tall as wide. CELL_ASPECT = cell_height / cell_width.
# Used to un-squash the image when mapping video pixels onto cells (DESIGN.md §3a).
CELL_ASPECT: float = 2.0
# Hard cap on rendered columns. Protects the per-frame byte budget on huge/fullscreen terminals
# (a 400-col truecolor frame is ~1.5 MB; DESIGN.md §5). The image letterboxes past this.
DEFAULT_MAX_COLS: int = 240
