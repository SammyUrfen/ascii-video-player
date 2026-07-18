# CLAUDE.md — ascii-video-player

A from-scratch terminal video player: decode any file with ffmpeg, render frames as ASCII / truecolor
half-blocks, pace to an audio-master clock. "Play Bad Apple in the terminal."

## Read these first (layered docs)
- **`DESIGN.md`** — feasibility + design rationale, trade-offs, honest limitations. The "why".
- **`PLAN.md`** — the FROZEN architecture contract + phase-by-phase build guide. The "what/where/order".
  Read §2 (contract) and §3 (invariants) before touching code.

## Environment
- Conda env: **`ascii-video-player`** (`conda activate ascii-video-player`). Spec in `environment.yml`.
- Package install: `pip install -e . --no-deps` (gives the `ascii-video-player` / `avp` commands).
- **System requirement:** `ffmpeg` / `ffprobe` / `ffplay` on PATH (not pip-installable).

## The gate (definition of done — never say done without it green)
```bash
conda run -n ascii-video-player ruff check .
conda run -n ascii-video-player ruff format --check .
conda run -n ascii-video-player mypy ascii_video_player
conda run -n ascii-video-player pytest
```
ffmpeg-gated tests auto-skip if ffmpeg is missing. `mypy --strict` covers the package; tests are
ruff-linted but not strict-typed (numpy generics).

## Operational safety
- This program takes over the terminal (alt screen, cbreak, hidden cursor). If you run it to verify,
  do it in a **throwaway terminal/tmux pane**, never the one you're driving from. `Ctrl-C` and every
  exit path restore the terminal (Invariant I6) — but if a broken build strands you, `reset` fixes it.
- Prefer a short, low-res clip for smoke tests (see `PLAN.md §7` for a one-line `lavfi` generator).
- Don't commit media (`*.mp4` etc. are gitignored) or the conda env.

## Status (see PLAN.md §4 for the live table)
Scaffold + pure core + **phases 1, 2, 3, 5 done and pty-live-verified**: silent playback (~27 fps,
clean teardown), color/half-block with live `m`/`c`/`b` toggles, Tier-1 ffplay audio (spawned + reaped
on `q`/`^C`), and pause/resize. Default render mode is **ascii**; colored-cell background is opt-in
(`b` / `--cell-bg`), gamma is live on the `↑`/`↓` arrows, and `space` also pauses the audio (SIGSTOP).
`--retro` 8-bit audio works at startup.
**Deferred:** Phase 4 (Tier-2 sounddevice sync — needs PortAudio + an ear), Phase 6's live retro toggle,
and Phase 7 optimizations. A/V *alignment* is an ear-calibration (0.10 s startup offset default).
