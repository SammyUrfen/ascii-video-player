"""The playback loop: wire decode → clock → render → terminal and pace frames to the master clock.

Phases 1/2/3/5 are live: silent + Tier-1-audio playback, colored/half-block render with m/c/b
toggles, live gamma on the arrow keys, pause (which also pauses the audio), and SIGWINCH resize.
See PLAN.md for the phase-by-phase contract.
"""

from __future__ import annotations

import time

import numpy as np
from numpy.typing import NDArray

from ascii_video_player import audio, clock, decode, probe, render, terminal
from ascii_video_player.config import ColorMode, PlayerConfig, RenderMode
from ascii_video_player.constants import CLEAR_SCREEN, CURSOR_HOME

# Fallback fps when ffprobe reports nothing usable (VFR/degenerate; DESIGN.md §6).
_DEFAULT_FPS = 30.0
# Cap on how long the render loop parks per idle tick when ahead of schedule.
_MAX_IDLE_SLEEP = 0.02
# Live brightness (gamma) via ↑/↓: gamma < 1 brightens, so ↑ (brighter) DECREASES the value.
# Clamped so it can't invert or blow out.
_GAMMA_STEP = 0.1
_GAMMA_MIN = 0.2
_GAMMA_MAX = 3.0

_COLOR_CYCLE = [ColorMode.TRUECOLOR, ColorMode.ANSI256, ColorMode.MONO]


def run(config: PlayerConfig) -> int:
    """Top-level entry: probe the file, start audio, own the terminal, play. Returns exit code."""
    info = probe.probe_video(config.path)
    fps = config.target_fps or info.fps or _DEFAULT_FPS
    audio_backend = _start_audio(config, info)
    clk = _make_clock(config, info, audio_backend)
    try:
        with terminal.managed_terminal() as term:
            return _play(config, info, fps, clk, term, audio_backend)
    finally:
        if audio_backend is not None:
            audio_backend.stop()  # stop ffplay on EVERY exit path (q, ^C, SIGTERM, EOF, error)


def _start_audio(config: PlayerConfig, info: probe.VideoInfo) -> audio.FFplayAudio | None:
    """Start Tier-1 ffplay audio when wanted and the file has a stream; else None (silent path).
    A missing/declined audio stream degrades to the monotonic clock, never a hard failure (I8)."""
    if not (config.audio and info.has_audio):
        return None
    retro = (
        audio.retro_af_filter(config.retro_bits, config.retro_hold) if config.retro_audio else None
    )
    backend = audio.FFplayAudio(config.path, retro)
    backend.start()
    return backend


def _make_clock(
    config: PlayerConfig, info: probe.VideoInfo, audio_backend: audio.FFplayAudio | None
) -> clock.SyncClock:
    """The master timeline. With a Tier-1 ffplay backend it is still a MonotonicClock, but its
    zero-point is pushed back by the audio start-up delay so video doesn't lead the sound for the
    whole clip (DESIGN.md §4). Sign matters: elapsed = monotonic - t0 + offset, so a NEGATIVE offset
    makes video LAG — which is correct, because ffplay buffers ~audio_startup_offset_s before its
    first sample is audible. (A constant offset is imperceptible; only drift is.)"""
    if audio_backend is not None:
        return clock.MonotonicClock(offset=-config.audio_startup_offset_s)
    return clock.MonotonicClock()


def _play(
    config: PlayerConfig,
    info: probe.VideoInfo,
    fps: float,
    clk: clock.SyncClock,
    term: terminal.ManagedTerminal,
    audio_backend: audio.FFplayAudio | None = None,
) -> int:
    render_mode = config.render_mode
    color_mode = config.color_mode
    cell_background = config.cell_background
    gamma = config.gamma

    geom = _geometry_for(term, info, render_mode, config.max_cols)
    producer = decode.start_producer(config.path, geom.pix_w, geom.pix_h, config.target_fps)

    paused = False
    pause_started = 0.0
    current = -1  # index of the most recently DISPLAYED frame
    last_frame: NDArray[np.uint8] | None = None

    clk.start()
    try:
        while True:
            if term.resized:
                term.resized = False
                geom, producer, current = _restart_at(
                    config, info, render_mode, term, producer, clk, fps
                )

            action = _read_action(term)
            if action == "quit":
                return 0
            if action == "toggle-pause":
                paused, pause_started = _toggle_pause(clk, paused, pause_started)
                if audio_backend is not None:  # freeze/thaw the sound with the picture (in sync)
                    if paused:
                        audio_backend.pause()
                    else:
                        audio_backend.resume()
            elif action == "toggle-mode":
                render_mode = _other_mode(render_mode)
                term.resized = True  # geometry depends on mode → force a rebuild next tick
            elif action == "cycle-color":
                color_mode = _next_color(color_mode)
            elif action == "toggle-bg":
                cell_background = not cell_background  # toggle colored-cell fill (no geom change)
            elif action == "gamma-up":
                gamma = max(_GAMMA_MIN, round(gamma - _GAMMA_STEP, 3))  # up arrow → brighter
            elif action == "gamma-down":
                gamma = min(_GAMMA_MAX, round(gamma + _GAMMA_STEP, 3))  # down arrow → darker

            if paused:
                if last_frame is not None:
                    term.write(
                        render.compose_frame(
                            last_frame,
                            render_mode,
                            color_mode,
                            config.ramp,
                            gamma,
                            cell_background,
                        )
                    )
                time.sleep(_MAX_IDLE_SLEEP)
                continue

            target = clock.target_frame(clk.elapsed(), fps)
            frame: NDArray[np.uint8] | None = None
            while current < target:
                item = producer.queue.get()
                if item is None:  # EOF
                    if config.loop:
                        geom, producer, current = _restart_at(
                            config, info, render_mode, term, producer, clk, fps, seek_s=0.0
                        )
                        clk.start()
                        break
                    return 0
                current += 1
                frame = item  # only the last (target) frame is composed — intermediates are dropped

            if frame is None:
                delay = clock.seconds_until(current + 1, fps) - clk.elapsed()
                if delay > 0:
                    time.sleep(min(delay, _MAX_IDLE_SLEEP))
                continue

            last_frame = frame
            term.write(
                render.compose_frame(
                    frame, render_mode, color_mode, config.ramp, gamma, cell_background
                )
            )
    finally:
        producer.stop.set()


def _geometry_for(
    term: terminal.ManagedTerminal,
    info: probe.VideoInfo,
    mode: RenderMode,
    max_cols: int,
) -> render.Geometry:
    size = term.size()
    return render.compute_geometry(size.cols, size.rows, info.width, info.height, mode, max_cols)


def _restart_at(
    config: PlayerConfig,
    info: probe.VideoInfo,
    mode: RenderMode,
    term: terminal.ManagedTerminal,
    old: decode.ProducerHandle,
    clk: clock.SyncClock,
    fps: float,
    seek_s: float | None = None,
) -> tuple[render.Geometry, decode.ProducerHandle, int]:
    """Recompute geometry and restart the decoder at the current position (or `seek_s`).

    Used for both resize and loop-restart. Seeking lands on the nearest preceding keyframe, so the
    re-indexed `current` is approximate — good enough for a resize hiccup; frame-exact resync is a
    Phase 5 refinement (DESIGN.md §3c).
    """
    old.stop.set()
    elapsed = clk.elapsed() if seek_s is None else seek_s
    geom = _geometry_for(term, info, mode, config.max_cols)
    producer = decode.start_producer(
        config.path, geom.pix_w, geom.pix_h, config.target_fps, start_s=max(0.0, elapsed)
    )
    term.write((CLEAR_SCREEN + CURSOR_HOME).encode())
    current = clock.target_frame(elapsed, fps) - 1
    return geom, producer, current


def _read_action(term: terminal.ManagedTerminal) -> str | None:
    """Poll one keystroke and map it to an action name (None if nothing pressed)."""
    key = term.poll_key(0.0)
    if key is None:
        return None
    if key in (b"q", b"Q"):
        return "quit"
    if key == b" ":
        return "toggle-pause"
    if key in (b"m", b"M"):
        return "toggle-mode"
    if key in (b"c", b"C"):
        return "cycle-color"
    if key in (b"b", b"B"):
        return "toggle-bg"
    if key in (b"\x1b[A", b"\x1bOA"):  # up arrow
        return "gamma-up"
    if key in (b"\x1b[B", b"\x1bOB"):  # down arrow
        return "gamma-down"
    return None


def _toggle_pause(clk: clock.SyncClock, paused: bool, pause_started: float) -> tuple[bool, float]:
    """Flip pause. For MonotonicClock we shift the timeline back by the paused duration so elapsed
    resumes smoothly; a real audio clock (Tier-2) would pause the stream instead (Phase 4)."""
    if not paused:
        return True, time.monotonic()
    if isinstance(clk, clock.MonotonicClock):
        clk.offset -= time.monotonic() - pause_started
    return False, 0.0


def _other_mode(mode: RenderMode) -> RenderMode:
    return RenderMode.ASCII if mode is RenderMode.HALF_BLOCK else RenderMode.HALF_BLOCK


def _next_color(mode: ColorMode) -> ColorMode:
    return _COLOR_CYCLE[(_COLOR_CYCLE.index(mode) + 1) % len(_COLOR_CYCLE)]
