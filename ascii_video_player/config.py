"""Runtime configuration: the render/color enums and the immutable PlayerConfig.

PlayerConfig is the single object threaded from `cli` into `player.run`. Fields and their names
are part of the architecture contract (PLAN.md) — do not silently rename or repurpose them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ascii_video_player.constants import DEFAULT_MAX_COLS, DEFAULT_RAMP


class RenderMode(StrEnum):
    """How a frame is turned into cells.

    HALF_BLOCK: one U+2580 per cell, fg=top px / bg=bottom px → 2 px/cell, the color "pixel" look.
    ASCII:      one ramp character per cell (1 px/cell) → the classic ASCII-art look; the B/W look
                lives here with COLOR_MODE=MONO.
    """

    HALF_BLOCK = "half-block"
    ASCII = "ascii"


class ColorMode(StrEnum):
    """Color depth of the emitted SGR codes.

    TRUECOLOR: 24-bit `\\x1b[38;2;r;g;bm` — needs a modern emulator (DESIGN.md §5/§6).
    ANSI256:   `\\x1b[38;5;Nm` — fewer bytes, parses faster, wider support.
    MONO:      no color codes at all — pure luminance ramp (the black-and-white mode).
    """

    TRUECOLOR = "truecolor"
    ANSI256 = "256"
    MONO = "mono"


@dataclass(frozen=True)
class PlayerConfig:
    """Immutable playback configuration. Constructed once in `cli.main`."""

    path: str
    render_mode: RenderMode = RenderMode.ASCII
    color_mode: ColorMode = ColorMode.TRUECOLOR
    ramp: str = DEFAULT_RAMP
    # Colored ASCII: fill each cell's background with the pixel color (glyph drawn in a contrasting
    # shade) so sparse glyphs don't wash out to a dark terminal bg. Toggle live with 'b'; enable at
    # start with --cell-bg. No-op in MONO / half-block. Default OFF: sparse glyphs are primary.
    cell_background: bool = False
    # Output gamma: <1 brightens (color + ramp density), 1.0 = unchanged. A knob for "too dark".
    gamma: float = 1.0
    # None → use the source fps reported by ffprobe. Set to force CFR pacing (DESIGN.md §6).
    target_fps: float | None = None
    max_cols: int = DEFAULT_MAX_COLS
    audio: bool = True
    # 8-bit audio toggle (DESIGN.md §3b). Applied to audio only; never changes the master timeline.
    retro_audio: bool = False
    retro_bits: int = 6  # 4–8 is the sweet spot; lower = crunchier
    retro_hold: int = 4  # sample-and-hold factor; effective_rate = source_rate / retro_hold
    # Tier-1 open-loop sync fudge: video runs this many seconds behind spawn to absorb the audio
    # player's start-up buffering, so it doesn't lead the sound all clip long (DESIGN.md §4).
    audio_startup_offset_s: float = 0.10
    loop: bool = False
