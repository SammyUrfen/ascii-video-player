"""Command-line front end: argparse → PlayerConfig → player.run. A thin dispatcher, no logic.

`build_parser`/`config_from_args` are pure and unit-tested; `main` wires them to playback and maps
failures to friendly messages + exit codes (never a raw traceback dumped over the alt screen).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence

from ascii_video_player import __version__, player
from ascii_video_player.config import ColorMode, PlayerConfig, RenderMode
from ascii_video_player.constants import RAMP_LONG, RAMP_SHORT

_RAMPS = {"short": RAMP_SHORT, "long": RAMP_LONG}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ascii-video-player",
        description="Play any video file as ASCII / half-block art in the terminal.",
    )
    p.add_argument("path", help="input video file (anything ffmpeg can read)")
    p.add_argument(
        "--mode",
        choices=[m.value for m in RenderMode],
        default=RenderMode.ASCII.value,
        help="render mode: ascii (character ramp, default) or half-block (color 'pixels')",
    )
    p.add_argument(
        "--color",
        choices=[c.value for c in ColorMode],
        default=ColorMode.TRUECOLOR.value,
        help="color depth: truecolor, 256, or mono (black & white)",
    )
    p.add_argument(
        "--ramp",
        choices=sorted(_RAMPS),
        default="short",
        help="ASCII ramp density (only used in --mode ascii)",
    )
    p.add_argument(
        "--fps", type=float, default=None, help="force a frame rate (default: source fps)"
    )
    p.add_argument(
        "--cell-bg",
        action="store_true",
        help="colored ASCII: fill each cell background with the pixel color (toggle live with 'b')",
    )
    p.add_argument(
        "--gamma",
        type=float,
        default=1.0,
        help="output brightness gamma (<1 brightens colored output; 1.0 = unchanged)",
    )
    p.add_argument("--max-cols", type=int, default=240, help="cap rendered columns (byte budget)")
    p.add_argument("--no-audio", action="store_true", help="disable audio (video-only playback)")
    p.add_argument("--retro", action="store_true", help="8-bit / bitcrushed audio (Phase 6)")
    p.add_argument(
        "--retro-bits", type=int, default=6, help="8-bit mode: bit depth (4–8 sweet spot)"
    )
    p.add_argument("--retro-hold", type=int, default=4, help="8-bit mode: sample-and-hold factor")
    p.add_argument("--loop", action="store_true", help="restart when the video ends")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def config_from_args(args: argparse.Namespace) -> PlayerConfig:
    """Turn a parsed namespace into the immutable PlayerConfig threaded through the player."""
    return PlayerConfig(
        path=args.path,
        render_mode=RenderMode(args.mode),
        color_mode=ColorMode(args.color),
        ramp=_RAMPS[args.ramp],
        cell_background=args.cell_bg,
        gamma=args.gamma,
        target_fps=args.fps,
        max_cols=args.max_cols,
        audio=not args.no_audio,
        retro_audio=args.retro,
        retro_bits=args.retro_bits,
        retro_hold=args.retro_hold,
        loop=args.loop,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the console scripts and `python -m ascii_video_player`."""
    args = build_parser().parse_args(argv)
    config = config_from_args(args)
    try:
        return player.run(config)
    except KeyboardInterrupt:
        return 130
    except NotImplementedError as exc:
        print(f"not yet implemented: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        # ffmpeg/ffprobe/ffplay not on PATH, or the input file is missing.
        print(f"missing file or tool: {exc}", file=sys.stderr)
        return 1
    except (subprocess.CalledProcessError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
