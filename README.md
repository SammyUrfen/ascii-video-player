# ascii-video-player

> Play any video file as ASCII / half-block art in your terminal — color or black-and-white,
> with an 8-bit audio mode and live resize. Yes, it's for playing Bad Apple. That's the point.

![Bad Apple playing as ASCII in the terminal](docs/demo.gif)

```
  ▀▀▀▀▀   decode ──► downscale (ffmpeg) ──► ASCII / ▀ half-block ──► one write() per frame
  ▀   ▀        paced to an audio-master clock, dropping frames to stay in sync
```

**Status:** phases 1–3 + 5 are live and verified — silent playback, color/half-block with live
toggles, Tier-1 (ffplay) audio, and resize/controls; the 8-bit `--retro` audio works at startup.
Tier-2 closed-loop sync (Phase 4) and the live retro toggle are deferred (need PortAudio + an ear);
Phase 7 optimizations are future work — see [`PLAN.md`](PLAN.md). Feasibility + design rationale
live in [`DESIGN.md`](DESIGN.md).

## Quick start

```bash
# 1. environment (conda)
mamba env create -f environment.yml      # or: conda env create -f environment.yml
conda activate ascii-video-player
pip install -e . --no-deps               # installs the `ascii-video-player` / `avp` commands

# 2. you also need ffmpeg on PATH (decode + audio); check:
ffmpeg -version

# 3. play — ascii character ramp by default; audio plays via ffplay
avp path/to/badapple.mp4
avp path/to/clip.mp4 --color mono            # classic B/W ASCII
avp path/to/clip.mp4 --mode half-block       # color "pixel" half-blocks
```

## Usage

```
avp <video> [options]
  --mode {ascii,half-block}     ascii = character ramp (default); half-block = color "pixels"
  --color {truecolor,256,mono}  color depth; mono = black & white
  --ramp {short,long}           ASCII ramp density (ascii mode)
  --cell-bg                     colored ascii: fill cell backgrounds with pixel color (toggle 'b')
  --gamma FLOAT                 brightness (<1 = brighter; default 1.0; live on ↑/↓ while playing)
  --fps FLOAT                   force a frame rate (default: source fps)
  --max-cols INT                cap rendered columns (protects the byte budget)
  --no-audio                    video-only
  --retro                       8-bit / bitcrushed audio (acrusher; --retro-bits / --retro-hold)
  --loop                        restart at end
```

**Controls (while playing):** `q` quit · `space` pause (audio too) · `↑`/`↓` brightness (gamma) ·
`m` ascii/half-block · `c` cycle color depth · `b` toggle colored-cell background · `Ctrl-C` always
restores your terminal.

## The gate (definition of done)

```bash
conda run -n ascii-video-player ruff check .
conda run -n ascii-video-player ruff format --check .
conda run -n ascii-video-player mypy ascii_video_player
conda run -n ascii-video-player pytest
```

Beyond the unit gate, `python scripts/verify_live.py` drives the real player on a pty over a
synthetic clip and checks the *live* invariants — pacing, single-clear-at-startup, clean teardown on
`q`/`Ctrl-C`, the margin-smear guard, the `m`/`c`/`b` + arrow-gamma controls, resize, and the audio
process lifecycle. The demo above is regenerated with `python scripts/record_demo.py` (+ [`agg`](https://github.com/asciinema/agg) to make the GIF).

## How it works

- **Decode:** one `ffmpeg` subprocess scales the frame down *inside its filter graph* and pipes raw
  `rgb24` (≈60 KB/frame, not 6 MB). A producer thread fills a bounded queue.
- **Render:** a luminance **ASCII ramp** (the character look — optional colored-cell background via
  `b` / `--cell-bg`; brightness live on `↑`/`↓` or `--gamma`) and a truecolor **half-block**
  (`▀`, fg=top px / bg=bottom px) that doubles vertical resolution and fixes the ~2:1 cell squash.
- **Sync:** audio is the master clock; video **drops frames** against it (never `sleep(1/fps)`).
- **8-bit audio:** bit-depth quantize + length-preserving sample-and-hold decimation.
- **Resize:** `SIGWINCH` → re-read size → rescale; terminal is always restored on exit.

Full rationale, trade-offs, and honest limitations: [`DESIGN.md`](DESIGN.md).
