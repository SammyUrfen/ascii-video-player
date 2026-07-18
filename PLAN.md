# PLAN.md — build contract + phase plan for ascii-video-player

**Read this before writing any code.** It is a *contract*, not a suggestion. `DESIGN.md` is the
feasibility/design reasoning (the "why"); this file is the "what/where/in-what-order", pinned to the
actual module and function names so a later pass can implement straight through it.

## 0. How to use this document

- The **Architecture Contract** (§2) is FROZEN. Do not rename modules, public functions, dataclass
  fields, enum members, or change their signatures/return shapes without updating this file *first*
  and noting it in §Changelog. Renaming a seam silently is the one thing that breaks a hand-off.
- The **Invariants** (§3) are correctness rules. Violating one is a bug even if tests pass.
- The **Status table** (§4) says what is real vs stubbed. Trust it over your assumptions.
- Each **Phase** (§6) tells you exactly which already-declared functions to fill in, the algorithm,
  the gotchas (cross-referenced to DESIGN.md), and a concrete *done-when* with a verification step.
- After finishing any phase: run the **green gate** (§5). "Done" means the gate is green AND the
  phase's live check passed. Never say done without verification.

## 1. What exists right now

A complete package skeleton with the *pure, deterministic* core implemented and unit-tested, and the
*I/O / device / live-loop* parts either implemented-but-not-live-verified or explicitly stubbed with
`NotImplementedError`. Concretely:

- **Implemented + unit-tested:** all of `render.py`, `probe.parse_frame_rate`, `decode.build_ffmpeg_cmd`,
  `decode.read_exact`, `audio.bitcrush`, `audio.retro_af_filter`, `audio.build_ffplay_cmd`,
  `clock.*`, `terminal.parse_winsize`, `cli.*`.
- **Implemented + ffmpeg-integration-tested:** `probe.probe_video`, `decode.iter_frames`,
  `decode.start_producer`.
- **Implemented, NOT yet live-verified** (needs a real tty/video — Phase 1/2/5): `terminal.ManagedTerminal`,
  `player.run` / `player._play` (video-only, MonotonicClock path).
- **Stubbed (`NotImplementedError`)**: `player._make_clock` audio branch, `audio.FFplayAudio`,
  `audio.SoundDeviceAudio`.

## 2. Architecture Contract (FROZEN)

### 2.1 Module map — one responsibility each (package-by-concern)

| Module | Owns | Must NOT |
|---|---|---|
| `constants.py` | Escape sequences, ramps, luma weights, `CELL_ASPECT`, `DEFAULT_MAX_COLS` | hold logic |
| `config.py` | `RenderMode`, `ColorMode`, `PlayerConfig` | import anything but `constants` |
| `probe.py` | ffprobe → `VideoInfo`; frame-rate rational parsing | decode frames |
| `decode.py` | ffmpeg spawn, partial-read-safe frame reader, producer thread + queue | know about cells/color |
| `render.py` | RGB frame → terminal bytes; geometry; SGR; ramp; half-block | do any I/O |
| `clock.py` | The `SyncClock` seam, monotonic clock, frame-target math | play audio |
| `audio.py` | 8-bit DSP; ffplay/sounddevice backends; audio argv | touch the terminal |
| `terminal.py` | tty size, alt-screen/cbreak, SIGWINCH, keys, **safe teardown** | render pixels |
| `player.py` | The integration loop: pace → drop → render → write → controls | reimplement any of the above |
| `cli.py` | argparse → `PlayerConfig` → `player.run`; error→exit-code mapping | contain playback logic |

Dependency direction (no cycles): `constants → config → {probe, decode, render, clock, audio, terminal} → player → cli`.

### 2.2 The public seam — signatures that must not drift

```python
# probe.py
@dataclass(frozen=True)
class VideoInfo: width:int; height:int; fps:float; duration_s:float|None; has_audio:bool
def parse_frame_rate(rate: str) -> float
def probe_video(path: str) -> VideoInfo

# decode.py            (pix_w × pix_h are PIXEL dims to scale to; NOT cells)
def build_ffmpeg_cmd(path,str, pix_w,int, pix_h,int, target_fps=None, start_s=0.0) -> list[str]
def read_exact(stream: IO[bytes], n: int) -> bytes | None      # loops over partial reads; None at EOF
def iter_frames(path, pix_w, pix_h, target_fps=None, start_s=0.0) -> Iterator[NDArray[uint8]]  # (pix_h,pix_w,3)
def start_producer(path, pix_w, pix_h, target_fps=None, start_s=0.0, maxsize=12) -> ProducerHandle
@dataclass
class ProducerHandle: thread; queue: Queue[NDArray|None]; stop: Event   # queue ends with a None sentinel

# render.py
@dataclass(frozen=True)
class Geometry: pix_w:int; pix_h:int; cell_cols:int; cell_rows:int      # cell_rows = pix_h // px_per_cell
def compute_geometry(term_cols, term_rows, video_w, video_h, mode, max_cols=240, cell_aspect=2.0) -> Geometry
def luminance(rgb) -> NDArray[float64]                                  # (H,W), Rec.601, 0..255
def ramp_indices(rgb, ramp_len) -> NDArray[intp]
def sgr_fg(r,g,b, color_mode) -> bytes
def sgr_fg_bg(fr,fg,fb, br,bg,bb, color_mode) -> bytes
def apply_gamma(rgb, gamma) -> NDArray[uint8]                           # <1 brightens; 1.0 identity (LUT)
def ascii_rows(rgb, ramp, color_mode, cell_background=False) -> list[bytes]   # colored-cell fill opt.
def halfblock_rows(rgb, color_mode) -> list[bytes]                      # rgb is (2*cell_rows, W, 3)
def compose_frame(rgb, mode, color_mode, ramp, gamma=1.0, cell_background=False) -> bytes  # ONE write

# clock.py
class SyncClock(Protocol): def start()->None; def elapsed()->float      # elapsed = master timeline seconds
@dataclass
class MonotonicClock(SyncClock): offset: float = 0.0
def target_frame(elapsed, fps) -> int                                  # floor(elapsed*fps)
def seconds_until(frame_index, fps) -> float

# audio.py
def bitcrush(samples: NDArray[float32], bits:int, hold:int) -> NDArray[float32]   # LENGTH-PRESERVING
def retro_af_filter(bits, hold, sample_rate=44100) -> str
def build_ffplay_cmd(path, retro_filter=None) -> list[str]
class FFplayAudio:      def start(); def pause(); def resume(); def stop()   # Phase 3 (Tier-1)
class SoundDeviceAudio: def start(); def elapsed()->float; def stop()  # Phase 4

# terminal.py
@dataclass(frozen=True)
class TermSize: cols:int; rows:int; xpix:int; ypix:int
def parse_winsize(packed: bytes) -> TermSize
def get_terminal_size(fd: int) -> TermSize
class ManagedTerminal:  # context manager; .resized: bool
    def size()->TermSize; def write(bytes)->None; def poll_key(timeout=0.0)->bytes|None; def cleanup()->None
def managed_terminal() -> ManagedTerminal

# player.py / cli.py
def run(config: PlayerConfig) -> int
def main(argv=None) -> int
```

### 2.3 Data-shape contract

- A decoded frame is always a **`numpy.uint8` array of shape `(pix_h, pix_w, 3)`**, channel order **RGB**
  (ffmpeg `rgb24`). It may be **read-only** (views the pipe buffer) — copy before mutating.
- `compute_geometry` returns pixel dims to feed `decode.*`. For **half-block**, `pix_h == cell_rows*2`;
  for **ascii**, `pix_h == cell_rows`. The renderer for each mode expects the matching pixel height.
- Audio PCM in DSP is **float32 in `[-1, 1]`**, mono. Convert int16↔float in the audio backend, never
  in `bitcrush`.
- `compose_frame` returns a single `bytes` that is written with exactly one `os.write` — see Invariant I3.

### 2.4 Do-not list

1. Do **not** rename any symbol in §2.2 or change a return shape without editing this file first.
2. Do **not** add a runtime dependency beyond `numpy` (and optional `sounddevice` for Tier-2) without
   a note here — ffmpeg/ffprobe/ffplay are the only external tools.
3. Do **not** implement a phase's work in a different module than the table assigns it.
4. Do **not** downscale frames in-process — ffmpeg's `scale` filter does it (DESIGN.md §2).
5. Do **not** replace the drop-to-clock pacing with `sleep(1/fps)` (Invariant I5).
6. Do **not** leave a `TODO` as a substitute for implementation; either implement or leave the
   documented `NotImplementedError` with its phase reference.

## 3. Invariants (correctness rules — hold these across every change)

- **I1 — Partial reads:** frames are assembled with `read_exact`; a short pipe read is never treated
  as a whole frame (DESIGN.md §2/§6). *The #1 bug if violated: colors smear diagonally.*
- **I2 — Length-preserving audio DSP:** `bitcrush` output length == input length. Dropping samples
  speeds audio up and desyncs it (DESIGN.md §3b).
- **I3 — One write per frame:** compose the whole frame into one `bytes`, then a single `os.write`.
  No per-cell writes, no per-cell flush (DESIGN.md §2). Prevents tearing + syscall storms.
- **I4 — Home, don't clear, per frame:** each frame starts with `\x1b[H` and overwrites in place;
  `\x1b[2J` runs only at startup/resize, never per frame (DESIGN.md §3c). Prevents flicker.
- **I5 — Audio is the master clock; video drops frames:** pace off `clk.elapsed()`, compute
  `target_frame`, and skip intermediate frames to catch up. Never per-frame `sleep(1/fps)`
  (DESIGN.md §4).
- **I6 — Idempotent teardown on every path:** termios + cursor + alt-buffer restored via
  context-manager `__exit__` **and** `atexit` **and** SIGINT/SIGTERM. `cleanup()` is safe to call
  twice (DESIGN.md §3c). *Never hand back a broken terminal.*
- **I7 — Signals on the main thread only:** register SIGWINCH/SIGTERM on the main thread; handlers
  only set a flag (`resized`) — no I/O inside a handler (DESIGN.md §3c/§6).
- **I8 — Graceful external failure:** a missing audio stream, VFR file, or absent truecolor must
  degrade (fallback clock / forced CFR / 256-or-mono), never hard-crash the player (DESIGN.md §6).

## 4. Status table

| Phase | Deliverable | Status | Verified by |
|---|---|---|---|
| 0 | scaffold, pure core, gate | **DONE** | ruff + mypy + pytest (this repo) |
| 1 | silent playback loop | **DONE** | pty live-verify: ~27 fps, single clear (I4), drop-to-clock (I5), clean teardown on `q`+`^C` (I6) |
| 2 | color + half-block + mode toggle | **DONE** | pty key-drive: `m`/`c`/`b` toggles verified; colored-bg + `--gamma` fix the "too dark" colored-ASCII look |
| 3 | audio (Tier-1 ffplay) | **DONE** | pty: ffplay spawns + is reaped on `q`/`^C`; A/V *alignment* is an ear test (0.10 s offset default) |
| 4 | sync + Tier-2 (sounddevice) | **DEFERRED** | only if Tier-1 visibly drifts; needs PortAudio (env.yml commented) + an ear |
| 5 | resize + controls | **DONE** | pty: pause freezes frame, SIGWINCH rebuilds geometry, keys `q`/space/`m`/`c`/`b` |
| 6 | 8-bit audio toggle | startup `--retro` works (ffplay acrusher argv verified) | live toggle + ear test deferred |
| 7 | measured optimizations (delta-SGR, diff) | not started | benchmark vs full-blit |

## 5. The green gate (definition of done for any change)

```bash
conda activate ascii-video-player      # or: conda run -n ascii-video-player <cmd>
ruff check .
ruff format --check .
mypy ascii_video_player
pytest
```
All four green + the phase's live check = done. ffmpeg-gated tests auto-skip if ffmpeg is absent.

## 6. Phase-by-phase build guide

### Phase 1 — silent playback (make the loop real)
**Files:** `player.py` (already drafted), `terminal.py` (already implemented).
**Do:** live-verify `player._play`'s video-only path. It already: reads size → `compute_geometry` →
`start_producer` → `clk.start()` → loop { pace via `target_frame`, drop to target, `compose_frame`,
`term.write` }. Confirm it obeys I3/I4/I5/I6 on a real terminal.
**Gotchas:** ONLCR — we emit `\r\n` between rows because cbreak leaves newline translation on. Ahead-of-schedule
path sleeps ≤ `_MAX_IDLE_SLEEP`. Ctrl-C must land you back in a clean shell (I6).
**Done when:** `avp clip.mp4 --no-audio` plays smoothly ~30 fps, no flicker, terminal intact on `q` and Ctrl-C.

### Phase 2 — color + half-block + toggles
**Files:** `render.py` (done), `player.py` (toggle wiring drafted).
**Do:** verify `--mode half-block --color truecolor` looks like a low-res image and `m`/`c` toggle
live (mode toggle forces a geometry rebuild via `term.resized = True`). Add a `--color 256` sanity
pass on a non-truecolor terminal.
**Gotchas:** half-block feeds `pix_h = cell_rows*2`; ascii feeds `pix_h = cell_rows` (Geometry handles
it — don't second-guess). Aspect correction is in `compute_geometry`; if the image looks squashed the
bug is there, not in the ramp.
**Done when:** color video is crisp, un-squashed; toggles are instant.

### Phase 3 — audio, Tier-1 (open-loop)
**Files:** `audio.FFplayAudio`, `player._make_clock`.
**Do:** implement `FFplayAudio.start` = `subprocess.Popen(build_ffplay_cmd(path, retro_filter))`;
`.stop` terminates it (guard against it already exiting — `-autoexit`). `_start_audio` starts it; the
audio branch of `_make_clock` returns `MonotonicClock(offset=-config.audio_startup_offset_s)` — the
offset is **NEGATIVE**: `elapsed = monotonic − t0 + offset`, so a negative offset makes video *lag*
the (buffered, not-yet-audible) sound (DESIGN.md §4). `run()` stops the process on every exit path.
**Gotchas:** the startup offset is empirical — measure it once and set `PlayerConfig.audio_startup_offset_s`.
A *constant* offset is invisible; only drift matters.
**Done when:** audio plays under the video; a short clip stays visually aligned.

### Phase 4 — sync hardening + Tier-2 (only if Tier-1 drifts)
**Files:** `audio.SoundDeviceAudio` (implements `SyncClock` via `elapsed`).
**Do:** ONLY if a 3–4 min clip visibly drifts. Add a second ffmpeg audio pipe
(`-f s16le -ar 44100 -ac 1 pipe:`), feed a `sounddevice.OutputStream` callback that pulls PCM and
increments `frames_played`; `elapsed()` = `frames_played / samplerate` (optionally − `stream.latency`).
Lazy-import sounddevice inside `start()`. In `_make_clock`, return the `SoundDeviceAudio` as the clock.
**Gotchas:** PortAudio system lib required (`environment.yml` has it commented). `time-pos`-style
readback is not available from `simpleaudio`/`paplay`; this is why Tier-2 exists (DESIGN.md §4).
**Done when:** a full Bad Apple run stays within ~±100 ms end-to-end.

### Phase 5 — resize + controls (frame-accurate)
**Files:** `player._restart_at`, `player._read_action`.
**Do:** live-verify SIGWINCH → `_restart_at` (recompute geometry, restart decoder at `start_s=elapsed`).
Controls mapped: `q`/space (also pauses audio via SIGSTOP)/`m`/`c`/`b`/`↑``↓` (arrows = live gamma). Optionally tighten resize resync (seek lands on a keyframe →
`current` is approximate; make it frame-exact if you care).
**Gotchas:** re-seek is keyframe-accurate, not frame-exact — acceptable for a resize hiccup. Pause
shifts `MonotonicClock.offset`; a Tier-2 clock must pause the *stream* instead.
**Done when:** dragging the terminal rescales live; keys respond without stalling the loop.

### Phase 6 — 8-bit audio toggle
**Files:** wire `audio.bitcrush` (done, tested) into whichever backend is live.
**Do:** Tier-1 → pass `retro_af_filter(bits, hold)` into `build_ffplay_cmd` (restart ffplay to toggle).
Tier-2 → branch per PCM block on `config.retro_audio`, calling `bitcrush(block, retro_bits, retro_hold)`
before the sink (instant toggle, one process — the preferred path, DESIGN.md §3b).
**Gotchas:** never let the retro filter change which frame maps to which second (I5). If it changes
sample rate/duration, recompute the `frames_played→seconds` divisor.
**Done when:** the retro toggle flips with no desync and sounds convincingly 8-bit.

### Phase 7 — measured optimizations (optional, profile first)
**Files:** `render.py`.
**Do:** ONLY after profiling shows the terminal write is the limiter (DESIGN.md §5). Add delta/run-length
SGR (emit a color escape only when it changes — big win on Bad Apple's flat regions), then diff-based
partial redraw. Benchmark each against the full-frame blit; keep it only if it wins.
**Gotchas:** delta-SGR is a *loss* on fully-changing color frames. Measure, don't assume.

## 7. Test-video recipes (no assets needed)

```bash
# tiny synthetic clip (what the test-suite generates automatically)
ffmpeg -f lavfi -i testsrc=size=320x240:rate=30:duration=5 -pix_fmt yuv420p sample.mp4
# with audio
ffmpeg -f lavfi -i testsrc=size=320x240:rate=30:duration=5 \
       -f lavfi -i sine=frequency=440:duration=5 -shortest sample_av.mp4
# the real thing: fetch a Bad Apple mp4 (e.g. yt-dlp) into this dir; it is .gitignored.
```

## 8. Stub inventory (grep for these when picking up work)

- `audio.SoundDeviceAudio.start/.elapsed/.stop` → Phase 4 (Tier-2, DEFERRED; build only if Tier-1 drifts)

## 9. Open decisions

- **Resize strategy:** currently (a) restart-ffmpeg-with-seek. Alternative (b) decode at fixed res +
  in-process resize gives smoother SIGWINCH at higher pipe cost (DESIGN.md §3c). Revisit if resize
  hiccups annoy.
- **Ramp default:** `RAMP_SHORT` (10 levels). Switch default to `RAMP_LONG` if ASCII mode looks flat.
- **Status line / HUD:** none yet. If added, reserve one row in `compute_geometry` (subtract from rows_cap).

## Changelog
- 2026-07-18 — initial scaffold; pure core implemented + tested; phases 3/4 stubbed. (contract v1)
- 2026-07-18 — Phase 1 live-verified via a pty harness (~27 fps on Bad Apple @120×40, I4/I5/I6 held).
  Three behavior fixes surfaced by that verification:
  - `render.compose_frame` now emits `RESET_SGR` **before** `CLEAR_TO_EOL` (was after). On
    background-color-erase terminals (kitty, konsole) `\x1b[K` painted the un-drawn right margin with
    the last cell's still-active background, smearing a dark band to the screen edge on any row whose
    rightmost cell was dark. Reset-first makes the margin the terminal's default bg. New invariant-style
    regression test: `test_compose_frame_never_erases_while_colored`.
  - Default `render_mode` changed `HALF_BLOCK` → `ASCII` (config + CLI). User wants the character-ramp
    look by default, not the solid fg=bg "fill block" that half-block produces on flat regions.
  - `decode.iter_frames` spawns ffmpeg with `stderr=DEVNULL`: the player owns the tty (alt screen +
    cbreak) so ffmpeg must never write to it; this also kills the teardown "Broken pipe" splatter.
- 2026-07-18 — Phase 2 completed + live-verified (pty key-drive of `m`/`c`/`b`). Fixed colored ASCII
  reading too dark on a dark terminal (reported for Crab Rave):
  - New `render.apply_gamma` (LUT, `<1` brightens color + ramp density); `PlayerConfig.gamma` + `--gamma`.
  - Colored-background ASCII: `ascii_rows(..., cell_background=True)` fills each cell's bg with the pixel
    color and draws the glyph in a *contrasting* shade (`_contrast_ink`) so it never looks like a solid
    fill block. `PlayerConfig.cell_background` (default on) + `--no-cell-bg` + a live `b` toggle.
  - Signature growth (contract §2.2 updated): `ascii_rows` gained `cell_background`; `compose_frame`
    gained `gamma, cell_background` (both optional, back-compatible). Controls now: `q` space `m` `c` `b`.
- 2026-07-18 — Phases 3 + 5 done & live-verified (pty); Phase 6 startup path done.
  - Phase 3 (Tier-1 audio): `audio.FFplayAudio.start/.stop` implemented (ffplay `-nodisp -vn -autoexit`,
    all std streams → DEVNULL). `player._start_audio` owns it; `run()` stops it on every exit path. The
    audio branch of `_make_clock` uses `MonotonicClock(offset=-audio_startup_offset_s)` — **negative**
    (PLAN's Phase-3 note had the sign backwards). Verified: ffplay spawns and is reaped on `q`/`^C`.
  - Phase 5: pause/resize/controls live-verified via pty (space freezes; SIGWINCH rebuilds geometry).
  - Phase 6 (startup): `--retro` flows `_start_audio` → `build_ffplay_cmd` → ffplay acrusher filter
    (argv verified). Deferred: live retro toggle + the "sounds 8-bit" ear test; Phase 4 (Tier-2
    sounddevice) pending an observed drift + PortAudio. A/V *alignment* itself is an ear-calibration.
- 2026-07-18 — UX pass from live feedback (all three pty-verified):
  - `cell_background` now defaults **OFF** (sparse glyphs are the primary look); `--no-cell-bg` →
    `--cell-bg` (opt-in). `b` still toggles live.
  - Live gamma on the `↑`/`↓` arrows: `terminal.poll_key` assembles exactly one escape sequence per
    call (a held key steps once/frame, no merge into an unrecognized blob); `_play` tracks mutable `gamma`.
  - Pause also pauses audio: `FFplayAudio.pause/resume` = SIGSTOP/SIGCONT; `stop()` SIGCONTs first so
    a paused ffplay still acts on SIGTERM. Verified: ffplay state=T on pause, running on resume.
