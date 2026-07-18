# Terminal Video Player ("Bad Apple in the Terminal") — Feasibility + Design

> Design/feasibility doc synthesized from a 6-track research sweep (video decode · ASCII/half-block
> rendering · A/V sync · 8-bit audio DSP · terminal control · prior-art performance) with an adversarial
> fact-check pass. Numbers are calibrated; corrections from the fact-check are folded in. Working name
> `ascii-video-player` — rename at will.

## 1. Verdict

**Feasible, and it's practically a genre** — decode is a solved non-problem, and the only genuinely hard part is A/V sync, which is "hard to get *drift-free*," not "hard to get *watchable*." Realistic target: **24–30 fps at ~100–160 columns** (so ~100–160 chars wide × 2× vertical pixels via half-blocks). That's comfortable on any modern GPU-accelerated terminal (kitty, alacritty, wezterm) and fine on modern gnome-terminal; it will *stutter and force frame drops* on xterm/older VTE/legacy conhost at truecolor. What's **easy**: piping frames out of ffmpeg, the luminance ramp, the half-block trick, SIGWINCH resize, the 8-bit audio filter. What's **genuinely hard**: keeping audio and video aligned over a 4-minute clip without a monotonic-clock-driven frame-drop discipline, and not leaving the user's terminal in a broken state on crash. Bad Apple specifically is the *easy* case for two reasons — it's 1-bit content (color is optional; the B/W ASCII ramp suffices) and it has no lip-sync, so the perceptual sync budget is wide (~±80–100 ms reads as synced, see §4).

## 2. Architecture

The pipeline is five stages, and the **only** architecturally load-bearing decisions are (a) downscale *inside ffmpeg* before the pipe, and (b) exactly one `write()` per frame.

```
  ┌─────────── decode process (ffmpeg, separate PID) ───────────┐
  │  demux → decode → scale=COLS:ROWS*2 → rawvideo rgb24 → stdout│
  └─────────────────────────────┬───────────────────────────────┘
                                 │ pipe (~60 KB/frame, NOT 6 MB)
                    ┌────────────▼────────────┐  producer thread
                    │ read W*H*3 bytes (loop   │  (pipe read releases GIL)
                    │ until full) → np.reshape │
                    └────────────┬────────────┘
                                 │
                        bounded queue (~8–15 frames, ~0.4 s)
                                 │
                    ┌────────────▼────────────┐  consumer / render thread
                    │ luminance/color convert  │  (numpy vectorized)
                    │ → compose ONE frame str  │
                    │ → single os.write(1,buf) │  paced to audio clock
                    └──────────────────────────┘
```

Stages:
1. **Decode + downscale (ffmpeg subprocess).** `ffmpeg -hide_banner -loglevel error -i in.mp4 -an -vf scale=COLS:(ROWS*2):flags=area -f rawvideo -pix_fmt rgb24 -`. Handles any container/codec ffmpeg supports; depends only on a system ffmpeg. The scale filter runs in SIMD C *inside* the decode process, so ~1920×1080→200×100 moves **60 KB/frame** across the pipe instead of ~6 MB — a ~100× bandwidth cut, and the single biggest architectural win. Add `-an` so ffmpeg doesn't try to mux audio into your rawvideo stream (audio is a separate pipeline, §3).
2. **Frame read.** Read exactly `W*H*3` bytes per frame, **looping until full** — pipe reads are partial and a short read desyncs every subsequent frame (colors smear). `np.frombuffer(buf, np.uint8).reshape(H, W, 3)`.
3. **Convert.** Vectorized in numpy (§3). Per-pixel Python f-strings over 10k cells at 30 fps is the one real CPU trap; never loop per cell.
4. **Compose one frame string.** Prepend `\x1b[H` (cursor home), build the whole grid into a `bytearray`, pad rows to full width (or append `\x1b[K` per row) so a smaller frame can't leave ghost glyphs.
5. **Single write/flush.** `os.write(1, buf)` once. One syscall = the emulator renders the frame atomically (no tearing) and you avoid a per-cell syscall storm.

**Producer/consumer:** a decode thread feeding a small bounded queue, a render thread draining it. Worth it because both decode latency (GOP/keyframe bursts, I/O) and convert+write are bursty; the queue absorbs jitter so the render loop hits its deadlines. **The GIL is a non-issue here** — ffmpeg decode is a separate *process* (true parallelism), pipe `read()` releases the GIL, numpy's heavy loops release the GIL, and terminal write is I/O. This is exactly the I/O + C-extension shape where Python threads genuinely overlap. Keep the signal registration + render loop on the **main thread** (Python delivers signals only there).

**Decode library choice (named trade-off):** the ffmpeg subprocess pipe is the right default — dependency-light, sees the exact bytes, any codec. PyAV (Cython libav bindings) is **up to ~2.5× faster** in a microbenchmark (mikeboers gist: 0.220 s vs 0.564 s decoding a 640×360 clip) — but that's a single startup-inclusive `real`-time run on a tiny clip, so steady-state per-frame gap is smaller, and **at a 33.3 ms/frame budget it's irrelevant** for real-time playback of modest-resolution content. Reserve PyAV only if you later want precise per-frame PTS (VFR sync), in-process seeking (for resize-restart), or to pull YUV planes and skip the RGB conversion. Skip moviepy (editing-oriented, buffers). Skip OpenCV unless already installed (heavy dep, returns BGR not RGB, unreliable fps/seek on VFR).

## 3. The three requested features

### 3a. Color vs B/W — two distinct render modes

There are **two different "looks,"** and the color/BW toggle mostly lives inside them:

**Mode A — true ASCII, luminance ramp (the "ASCII art" look; this is the B/W mode).** Compute luminance `L = 0.299R + 0.587G + 0.114B`, index into a ramp `' .:-=+*#%@'` (dark→light), one char per cell, ~1 byte/cell. Optionally wrap each char in a truecolor fg SGR for "colored ASCII." Pure-luminance no-SGR is the cheapest possible output and the natural aesthetic match for Bad Apple + 8-bit audio.

**Mode B — truecolor half-block "pixel" mode (the high-fidelity color look).** Use `▀` (U+2580, upper half-block). Set **foreground = top pixel, background = bottom pixel** → two colored pixels per character cell, doubling vertical resolution. This is the exact trick timg/chafa/hiptext use. Escape shapes:
- fg truecolor: `\x1b[38;2;R;G;Bm`
- bg truecolor: `\x1b[48;2;R;G;Bm`
- combined (fewer bytes): `\x1b[38;2;R;G;B;48;2;R;G;Bm▀`
- Use **semicolons**, not colons (some emulators only accept the semicolon SGR variant).

**Cell-aspect-ratio correction (critical, easy to get wrong):** terminal cells are ~2:1 tall (twice as tall as wide). Mapping video pixels 1:1 to cells stretches the image vertically 2×. The half-block trick *fixes this for free* (2 pixels/cell → you scale to `COLS × ROWS*2`). For the pure-ASCII ramp mode (1 pixel/cell) you must instead scale height by ~0.5 (target `COLS × ROWS`, not `COLS × ROWS*2`) or it looks squashed. For true aspect correction you can read xpixel/ypixel from `TIOCGWINSZ`.

**256-color fallback:** `\x1b[38;5;Nm` — fewer bytes, parses faster, for terminals without truecolor. Expose it (and the BW path) rather than assuming `COLORTERM=truecolor`.

### 3b. 8-bit / retro audio toggle

Two operations define the "8-bit" sound: **bit-depth reduction** (quantize to N levels — "bitcrush") and **sample-rate reduction** (sample-and-hold decimation → aliased highs, the Nintendo timbre). Optional waveshaping distortion on top.

**Option 1 — ffmpeg `acrusher` (least code, clunky toggle):**
```
-af "acrusher=bits=6:samples=8:mode=log:mix=1,aresample=44100"
```
Corrected parameter facts (from ffmpeg-filters docs; `acrusher` exists since FFmpeg 3.2, Aug 2016):
- `bits` (1–64, default 8) — bit-depth reduction; **4–8 is the sweet spot**.
- `samples` (1–250, default 1) — **sample-and-hold decimation count, NOT a target sample rate**; `samples=8` holds each sample for 8 outputs (effective rate ÷8) and does *not* change stream length. Don't confuse with `-ar`/`aresample`, which actually resample.
- `mix` (0–1, **default 0.5**) — wet/dry. **The default is only half-strength**; set `mix=1` or the crush is disappointingly subtle. This is the #1 gotcha.
- `mode` (`lin`|`log`, default `lin`) — `lin` = uniform quantization steps that *gate quiet passages to silence*; `log` = logarithmic spacing, documented as "much more 'natural'... doesn't gate low signals" (human ear is logarithmic). Prefer `log` for music. (The "log for music / lin for harsh SFX" split is a reasonable aesthetic call, not a documented fact.)
- `aa` (0–1, default 0.5) — acrusher's **own** internal anti-aliasing. Note: the "upsample 2–4× with `aresample` before the filter" advice you'll see quoted belongs to the **`alimiter`** filter docs, *not* acrusher — acrusher handles aliasing via `aa`. Don't cargo-cult a pre-upsample for acrusher.

The lo-fi shortcut without explicit bitcrush: `-ac 1 -ar 8000..22050 -ab 64k` (mono + downsample already reads as retro).

**Option 2 — in-process numpy (recommended; instant toggle, one process).** You're already spawning ffmpeg; add a second raw audio output `-f s16le -ar 44100 -ac 1 pipe:` and branch on a bool per audio block before handing PCM to the sink (sounddevice/PyAudio/SDL):
- **Quantize** (do it in float `[-1,1]`, not int16, to avoid asymmetric rounding / DC offset): `levels = 2**N; y = np.round(x * (levels/2)) / (levels/2)`.
- **Rate-crush by sample-and-hold** *that preserves array length*: `hold = orig_sr // target_sr; y = x[(np.arange(len(x))//hold)*hold]`. **The subtle correctness bug:** if you literally drop samples (return a shorter array) you speed the audio up and desync from video — you must alias in place, not shorten.
- Optional soft distortion: `y = np.tanh(k*y)`.

The aliasing from decimation *is the point* — don't reflexively filter it away. In-process wins because the original↔8-bit toggle is a per-block branch on a bool; the ffmpeg path forces either two decode pipelines or an ffmpeg restart with a changed `-af`.

### 3c. Dynamic resize (SIGWINCH) + clean teardown

**Resize:** register `signal.signal(signal.SIGWINCH, handler)` where the handler does **only** `resized = True` (never do I/O or re-render in a signal handler — signals interrupt between bytecode ops and a re-entrant terminal write corrupts a half-drawn frame). The render loop checks the flag, re-reads size, recomputes the grid, and rescales. Under PEP 475 (Py3.5+) `sleep`/`read` auto-retry on EINTR, so a resize won't corrupt a blocking call — you just handle it next iteration.

**Read the size correctly:** `os.get_terminal_size(sys.stdout.fileno())` (does the `TIOCGWINSZ` ioctl directly), **not** `shutil.get_terminal_size()` — shutil checks the `COLUMNS`/`LINES` env vars first and returns a stale fixed size if they're exported (common in some shells/CI), defeating live resize. Raw primitive: `fcntl.ioctl(fd, termios.TIOCGWINSZ, <8-byte struct: rows,cols,xpix,ypix>)`.

*Legitimate simplification:* skip the signal entirely and just poll `os.get_terminal_size()` every frame, comparing to last — one ioctl/frame, up-to-one-frame latency, zero signal-safety concerns. Perfectly fine for a video player.

**Rescale mechanism (named trade-off):** either (a) **restart ffmpeg** at the new `scale=` geometry and seek back to the current PTS — simple, small hiccup, geometry is fixed at ffmpeg launch so this is the honest way to change it; or (b) decode at a **fixed modest resolution** and do the final cheap resize in-process (numpy/Pillow) per frame — smoother SIGWINCH but you pay to move larger frames across the pipe. Decide up front.

**Teardown (get this right or you hand back a broken terminal):**
- At startup, once: enter alt screen + hide cursor → `\x1b[?1049h\x1b[?25l`. (1049 also saves/restores the shell's scrollback, so exit is clean.) Save termios; `tty.setcbreak(fd)`.
- On **every** exit path: restore termios (`tcsetattr(fd, TCSADRAIN, saved)`), show cursor `\x1b[?25h`, leave alt buffer `\x1b[?1049l`.
- **`atexit` alone is insufficient** — it does *not* run on SIGTERM/SIGHUP (default action kills the process first). Use a context-manager `__exit__` (covers exceptions) **plus** `atexit` **plus** explicit SIGINT/SIGTERM handlers, all calling the **same idempotent** cleanup (it can be reached from multiple paths). Prefer `cbreak` over raw `setraw`: cbreak leaves `ISIG` on so Ctrl-C still raises SIGINT — wire that to cleanup as a guaranteed escape hatch; raw mode traps the user if your quit key breaks.

**Never `\x1b[2J` every frame** — clearing-then-repainting is the canonical flicker bug. Home with `\x1b[H` and overwrite in place; clear once, right after entering the alt buffer.

## 4. The hard part: A/V sync

**Audio is the master clock; video chases it.** Audio glitches are far more perceptible than a dropped video frame, so audio must never wait on the render loop. This is exactly what ffplay (`-sync audio`, its default) and mpv do internally — copy it.

**Why naive per-frame `sleep(1/fps)` drifts monotonically:** `sleep` is a *lower bound* only (OS scheduling jitter, GIL, GC pauses), and per-frame sleep also fails to subtract the render cost, so your effective period is `1/fps + render_time` — every frame runs long, drift accumulates. Even *perfect* sleeps run against a different crystal than the audio DAC. (Concrete negative example: joelibaceta/video-to-ascii computes its delta with `time.process_time()` — CPU time, not wall — and never drops frames; it drifts. Always `time.monotonic()`.)

**The correct primitive — drop/repeat to a single clock:** each iteration compute `target = int(t * fps)` and *skip forward* to that frame (decode-but-don't-convert the intermediate ones; with an ffmpeg rawvideo pipe you read+discard their bytes; OpenCV would `grab()` without `retrieve()`). If you're *ahead*, sleep until `(cur+1)/fps`. Skipping is the *correct* failure mode; stalling video is acceptable, stalling audio is not.

**Two tiers (ship Tier 1 first):**
- **Tier 1 — open-loop, ~an afternoon.** Play audio fire-and-forget: `ffplay -nodisp -vn -autoexit` (or `mpv --no-video`). Drive video off `t = time.monotonic() - t0` with frame-drop. The one non-obvious tuning: the **zero-point is fuzzy** — `t0` at spawn is wrong because the player buffers ~50–150 ms before the first sample hits the DAC, so video runs that far *ahead* for the whole clip. Bake one empirically-measured constant offset into `t0`. A *constant* offset is invisible; only *drift* is perceptible. This kills ~95% of drift.
- **Tier 2 — closed-loop, only if a 3-min clip visibly drifts.** Go in-process with `python-sounddevice`: an `OutputStream` callback pulls PCM from a queue and accumulates a `frames_played` counter; the master clock is `audio_t = frames_played / samplerate` (optionally minus `stream.latency`). This closes the loop against the actual DAC and removes crystal drift + startup-offset guessing entirely.

**Out-of-process middle option:** mpv with `--input-ipc-server`, querying `time-pos` over a Unix socket for the true audio clock without going in-process — more robust than open-loop monotonic, less code than a sounddevice callback. (Handle a null `data` field: `time-pos` is briefly null before playback and while seeking/paused-at-EOF.) Note what *doesn't* work: `simpleaudio`/`paplay`/`aplay` give **no** position readback; `pygame.mixer.music.get_pos()` counts *mixed* bytes (interpolated with wall-clock between callbacks), so it *leads* the audible position by roughly the buffer latency and has a known cumulative-drift bug — usable as a coarse master, worse than sounddevice.

**Keep audio-as-master in the 8-bit mode:** apply the retro filter to the *audio only* and keep mapping video to audio *time*. If the filter changes sample rate/duration, recompute `samplerate` for the `frames_played→seconds` math — but never let it change which frame maps to which second.

**"Good enough," honestly quantified:** ITU-R BT.1359 *detectability* for lip-sync is ~+45 ms (audio lead) to −125 ms (audio lag), with *acceptability* wider (~+90 to −185 ms) — and those are the *tightest* case (speech gives a precise visual reference). Non-speech/music has a broader temporal-integration window (~200–450 ms in the literature). So for abstract animation, ±80–150 ms reads as synced. **Caveat:** Bad Apple has sharp silhouette cuts *beat-matched to musical onsets*, and transient onsets *narrow* the binding window; trained musicians detect smaller offsets. So target the tighter end — **~±80–100 ms** — and know the budget shrinks at moments where a visual cut lands on a beat. Sub-frame precision is a fantasy given Python's ~1–15 ms sleep granularity + GC; don't build control logic assuming better than ~one frame of timing resolution.

## 5. Performance reality

**Bytes-per-frame (truecolor half-block), corrected math:** a half-block cell that changes color every frame (typical for video — you *can't* delta it) needs both fg and bg SGR: `\x1b[38;2;R;G;B;48;2;R;G;Bm▀` ≈ **30–40 bytes/cell** worst case, not 20. So:
- 100×50 cells = 5,000 cells → ~150–200 KB/frame → **~5–6 MB/s at 30 fps**.
- 200×100 cells = 20,000 cells → ~600–800 KB/frame → **~18–24 MB/s at 30 fps**.
- Pure-luminance BW ASCII: ~1 byte/cell → ~5 KB/frame, negligible.

**The pty pipe is never the bottleneck** (kernel pipes move hundreds of MB/s–GB/s). **The terminal *emulator's* escape-sequence parse + internal-screen-buffer update + glyph render is** — and it is **strongly emulator-dependent**, so don't state it as a universal "usually." kitty's own parser benchmarks (rendering suppressed, so real rendered throughput is *lower*): CSI/color-heavy throughput **kitty 59.8 MB/s, alacritty 32.5, gnome-terminal 16.1, xterm 0.6**. Windows Terminal per-character color is a *reporter-observed* ~40× slower than single-color (a GitHub issue observation, not an instrumented maintainer benchmark, and version-specific). Net ordering: **decode ≪ your string-building ≪ terminal parse+render.** Consequence: at ~100–140 cols/30 fps you're comfortably inside every fast terminal's budget; at 200 cols truecolor you approach the ceiling on slower emulators and *must* drop frames rather than assume on-time render.

**What caps fps × resolution:** the terminal's color-SGR ingest rate. Highest-leverage mitigations: (1) one `write()` per frame; (2) **delta/run-length SGR** — emit a new color escape only when it changes from the previous cell (on Bad Apple's flat black/white regions this cuts bytes-per-frame several-fold and is the difference between 100 and 200 cols being viable — *but* it doesn't help fully-changing color frames, where it's a slight net loss); (3) diff-based partial redraw (`\x1b[row;colH` + changed runs only — this is what ncurses `doupdate`/notcurses do; ship full-frame blit first, add diff as a *measured* optimization); (4) 256-color instead of truecolor; (5) drop to the 1-byte/cell ASCII ramp.

**Does language matter?** For the I/O bottleneck, **barely** — ffmpeg does decode regardless, and the terminal is the ceiling. It matters on the **producer side**: a per-cell Python f-string loop (20k cells × 30 fps = 600k+ iterations/s) is what actually forces people to C/Go/Rust — but **numpy vectorization closes that gap**. The native tools (chafa SIMD, timg multithreaded, notcurses) exist to push *larger grids* (200+ cols) and cleaner diffing, not because 30 fps at 100 cols needs C. If Python's producer ever bottlenecks at large grids, rewrite *only* the frame-encoding hot loop in Cython/Go/Rust, keeping ffmpeg for decode — unnecessary for the target here.

## 6. Things to be wary of (beyond what was asked)

- **Partial pipe reads** — a single `read()` may return < `W*H*3` bytes. Loop until full or every subsequent frame desyncs (colors smear diagonally). The #1 correctness bug.
- **VFR files** make any single nominal fps wrong (phone videos, screen recordings are commonly VFR). Either force CFR in the filter chain (`-vf fps=30,scale=...`) or pace off PTS. `r_frame_rate` is an exact rational like `"30000/1001"` — eval it, don't `float()` the string; `avg_frame_rate` = frames/duration is better for VFR.
- **Files with no audio stream** — your audio pipeline/master-clock must fall back to a monotonic clock. Probe with ffprobe first; don't assume a stream exists.
- **No truecolor** — don't assume `\x1b[38;2;…`. Detect `COLORTERM=truecolor/24bit`; provide a 256-color (`\x1b[38;5;Nm`) and a BW fallback. (Your color/BW toggle already gives you the BW escape hatch.)
- **Tearing/flicker** — caused by multiple writes per frame or `\x1b[2J` every frame. One `write()`, home-and-overwrite.
- **Broken terminal on crash** — covered in §3c but worth repeating: idempotent cleanup via context-manager + atexit + SIGTERM/SIGINT handlers; atexit does NOT cover `kill`.
- **Non-blocking key input** — `tty.setcbreak(fd)` + `select.select([sys.stdin],[],[],0)` (timeout 0 = non-blocking poll) + `os.read()`, polled once per frame so the loop never stalls. cbreak keeps Ctrl-C live as SIGINT. Move rendering to a worker thread and **SIGWINCH won't reach it** — signals arrive only on the main thread.
- **Audio device latency** — PortAudio default is tens of ms; PulseAudio can be *hundreds*. It's a constant offset (invisible if constant); subtract `stream.latency` only if going closed-loop.
- **Child audio process dying** — handle SIGCHLD / use `-autoexit`; otherwise video keeps "playing" against a clock whose audio is already gone.
- **Very small terminals** (fewer cols than the scale can meaningfully use) — clamp to a minimum; **very large** (fullscreen 4K terminal at 400+ cols truecolor) will blow the byte budget — cap max cols and let the image letterbox.
- **Aspect ratio** — cells are ~2:1; half-blocks fix vertical, but you still correct horizontal sampling via the ffmpeg `scale` geometry (and `setsar` if needed) or the image looks squashed.
- **Unicode support** — `▀`/`▄` (half), quarter-blocks, and sextants (U+1FBxx) require a font/terminal that renders them; sextants especially are spotty. Half-blocks are the safe, portable choice.
- **SSH/tmux/mosh** — every SGR sequence gets re-parsed at each layer, adding terminal-side cost; tmux may also strip/rewrite truecolor unless `Tc`/`RGB` is set in its terminfo. Test under your actual multiplexer, not just a bare terminal.

## 7. Recommended stack + language

**Recommendation: Python + stdlib (`subprocess`, `termios`/`tty`/`select`, `signal`) + numpy + `python-sounddevice`.** Rationale: it's the **fastest path to a working Bad Apple demo**, ffmpeg does the heavy lifting so the interpreter is off the hot path, and the producer-side CPU trap (per-cell string building) is neutralized by numpy vectorization. It matches the "understand the primitive, ffmpeg-for-decode is fine" stance — you write the luminance ramp, the half-block SGR composer, the sync loop, and the bitcrush by hand, and only *decode* is delegated. **Its ceiling is real and worth naming:** at high resolution (200+ cols truecolor) the combination of Python's per-frame overhead and the terminal-write bottleneck may cap you below 30 fps; for the ~100–160-col target it won't.

**Named alternatives and what each buys:**
- **Go** — an active learning language. Buys: genuine parallelism without GIL caveats, cleaner producer-side hot loop (no numpy dependency), single static binary. Costs: more ceremony, early-beginner friction, and it **doesn't move the terminal-write ceiling** (that's emulator-side). Good if the point is *learning Go*, not fastest-demo.
- **C++/Rust** — buys the most headroom: 200+ cols at 60 fps, sub-frame timing, SIMD frame encoding. Costs: most ceremony, and again the terminal is still the ceiling for color-heavy output. Only worth it if pushing large grids is the goal.
- **"Consume the abstraction" baselines (use as oracles, not the build):** `mpv --vo=tct` already plays synced terminal video with **zero sync code** — the honest baseline that "already solved this"; `chafa` (best-in-class converter, `ffmpeg … | chafa`) as an output-quality oracle to compare your ASCII mapping against; `timg`/`notcurses` as reference implementations of half-block and sub-cell diffing. These are references to *beat*, not the learning target.

## 8. Phased build plan (from-scratch-friendly, verifiable milestones)

- **Phase 0 — one static image.** ffmpeg-decode a single frame → luminance ramp → print. Verifies decode pipe, partial-read loop, ramp, aspect correction. *Done when:* a recognizable still renders un-squashed.
- **Phase 1 — silent playback.** Loop frames, pace off `time.monotonic()` with frame-drop, alt-screen + hide-cursor + single-write-per-frame + clean teardown. *Done when:* a clip plays smoothly at ~30 fps with no flicker and the terminal is intact on Ctrl-C.
- **Phase 2 — color + half-block mode.** Add the `▀` fg/bg truecolor renderer and a runtime toggle between it, colored-ASCII, and BW-ramp. Add a 256-color fallback. *Done when:* color video is crisp and toggling modes is instant.
- **Phase 3 — audio (Tier 1).** Fire-and-forget `ffplay -nodisp`; measure and bake the startup offset. *Done when:* audio plays under the video.
- **Phase 4 — sync.** Confirm drop-to-monotonic-clock holds over a 3–4 min clip; if it drifts, go Tier 2 (sounddevice DAC clock). *Done when:* a full Bad Apple run stays within ~±100 ms end-to-end.
- **Phase 5 — resize + controls.** SIGWINCH-flag (or per-frame size poll) + rescale mid-playback; `select`-poll keys for pause/quit/mode-toggle. *Done when:* dragging the terminal resizes live and keys respond without stalling the loop.
- **Phase 6 — 8-bit audio.** In-process numpy quantize + length-preserving sample-and-hold, toggled by a bool per audio block. *Done when:* the retro toggle flips instantly with no desync.
- **Phase 7 (optional) — measured optimizations.** Delta/run-length SGR, then diff-based partial redraw — added *only* after profiling shows the terminal write is the limiter, and benchmarked against full-frame blit.

## 9. Calibrated limitations / non-goals

- **Not frame-perfect A/V sync.** Target is ~±80–100 ms (perceptually synced for non-lip-sync content), not broadcast lip-sync. Sub-frame precision is not achievable through Python + a terminal and is not attempted.
- **Not a real media player.** No seeking UI, no subtitles, no playlists, no hardware-decode tuning, no network streaming. It plays a local file front-to-back with pause/quit/mode toggles.
- **Truecolor-terminal-dependent for the color mode.** Full fidelity assumes a modern GPU-accelerated emulator (kitty/alacritty/wezterm/modern gnome-terminal). On xterm/legacy VTE/old conhost, expect frame drops at truecolor; the BW/ASCII and 256-color paths are the fallbacks, not equivalents.
- **fps × resolution is capped by the terminal, not the code.** ~100–160 cols at 30 fps is the comfortable envelope; 200+ cols truecolor at 30 fps is emulator-dependent and may drop frames. This is a property of terminal escape-sequence throughput, not something more optimization removes.
- **VFR handling is pragmatic, not exact** — paced by wall clock with frame-drop (or forced CFR), not per-PTS presentation unless you move to PyAV.
- **"Retro audio" is a lo-fi *effect*, not a chiptune *cover*.** Bitcrush + decimation reproduce the *timbre*; they do not resynthesize the track into actual NES/APU voices. A true automatic chiptune cover (audio → notes → chip synth) is a deliberate **non-goal** — it is not achievable in pristine condition today. The blocker is polyphonic transcription of a full mix: the 2025 AMT Challenge shows note precision collapsing from ~0.91 on solo tracks to ~0.46 at three instruments, and a full EDM/vocal mix is far denser and dirtier than that. Monophonic pitch→square-wave tools (YIN-based, e.g. Tembrica) track only the single dominant voice and audibly "jump between instruments" on a mix. Pristine chiptune requires human-authored notes (a MIDI/NSF) — which we deliberately do not attempt to derive automatically.
- **Half-block resolution only.** Quarter-block/sextant sub-cell rendering and terminal graphics protocols (kitty/sixel) are explicitly out of scope — that's a different (bitmap) primitive, and half-blocks are the portable choice that keeps this "ASCII in the terminal."
