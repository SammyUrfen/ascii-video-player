"""Audio: the 8-bit/retro DSP (implemented + tested) and the playback-backend seam (stubs).

`bitcrush` and the ffmpeg-filter/argv builders are pure and unit-tested. The actual playback
backends — Tier-1 open-loop ffplay and Tier-2 in-process sounddevice — are Phase 3/4 and raise
NotImplementedError with the exact contract in their docstrings (DESIGN.md §4).
"""

from __future__ import annotations

import contextlib
import signal
import subprocess

import numpy as np
from numpy.typing import NDArray


def bitcrush(samples: NDArray[np.float32], bits: int, hold: int) -> NDArray[np.float32]:
    """8-bit-ify float PCM in [-1, 1]: quantize to 2**bits levels + sample-and-hold decimation.

    LENGTH-PRESERVING by construction: the returned array is exactly as long as the input. Dropping
    samples would shorten the block, speed the audio up, and desync it from the video clock — so we
    alias in place instead (repeat each held sample), which is what produces the gritty
    down-sampled timbre (DESIGN.md §3b). Quantizing in float (not int16) avoids asymmetric rounding
    and DC offset.
    """
    if bits < 1:
        raise ValueError("bits must be >= 1")
    if hold < 1:
        raise ValueError("hold must be >= 1")
    x = samples.astype(np.float32, copy=False)
    levels = float(2**bits)
    half = levels / 2.0
    crushed = np.round(x * half) / half  # bit-depth reduction
    if hold > 1:
        n = crushed.shape[0]
        held_idx = (np.arange(n) // hold) * hold  # sample-and-hold, same length
        crushed = crushed[held_idx]
    out: NDArray[np.float32] = np.clip(crushed, -1.0, 1.0).astype(np.float32)
    return out


def retro_af_filter(bits: int, hold: int, sample_rate: int = 44100) -> str:
    """Build the ffmpeg -af chain for the 8-bit sound via acrusher (the low-code alternative).

    `mix=1` is deliberate: acrusher's default mix is only 0.5 (half wet), which sounds
    disappointingly subtle — the #1 acrusher gotcha (DESIGN.md §3b). `mode=log` preserves quiet
    detail (more musical than `lin`, which gates low signal to silence).
    """
    return f"acrusher=bits={bits}:samples={hold}:mode=log:mix=1,aresample={sample_rate}"


def build_ffplay_cmd(path: str, retro_filter: str | None = None) -> list[str]:
    """argv for fire-and-forget audio playback (Tier-1 master clock; DESIGN.md §4)."""
    cmd = ["ffplay", "-hide_banner", "-loglevel", "error", "-nodisp", "-vn", "-autoexit"]
    if retro_filter:
        cmd += ["-af", retro_filter]
    cmd.append(path)
    return cmd


class FFplayAudio:
    """Tier-1 open-loop audio backend: spawn ffplay, treat wall-clock (+ startup offset) as master.

    Fire-and-forget playback (DESIGN.md §4). This class OWNS the ffplay process, not the clock — the
    player pairs it with a `clock.MonotonicClock` whose zero-point is pushed back by the measured
    start-up delay so the (silent-until-buffered) audio doesn't trail the video all clip. ffplay's
    std streams all go to DEVNULL: the player owns the tty, so ffplay must never read or write it.
    `-autoexit` (in build_ffplay_cmd) stops ffplay when the clip ends.
    """

    def __init__(self, path: str, retro_filter: str | None = None) -> None:
        self.path = path
        self.retro_filter = retro_filter
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self._proc = subprocess.Popen(
            build_ffplay_cmd(self.path, self.retro_filter),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def pause(self) -> None:
        """Suspend playback (SIGSTOP) so a paused video also silences the sound, staying in sync.
        ffplay has no display to receive a 'p' key under -nodisp, so we freeze the whole process."""
        self._send(signal.SIGSTOP)

    def resume(self) -> None:
        """Continue after pause (SIGCONT); ffplay picks up where it was frozen."""
        self._send(signal.SIGCONT)

    def _send(self, sig: int) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.send_signal(sig)

    def stop(self) -> None:
        """Terminate ffplay. Idempotent + safe if it was never started or already exited on its own
        (`-autoexit` may end it before we do — DESIGN.md §6 'child audio process dying'). SIGCONT
        first in case it is paused, so it can act on the SIGTERM instead of staying stopped."""
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.send_signal(signal.SIGCONT)
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()


class SoundDeviceAudio:
    """Tier-2 in-process backend: a sounddevice OutputStream that IS the master clock.

    PHASE 4 (DESIGN.md §4). Only build this if Tier-1 visibly drifts over a 3–4 min clip. Contract:
      - Pull PCM from ffmpeg's second output pipe (`-f s16le -ar 44100 -ac 1 pipe:`), convert to
        float32 [-1, 1], optionally apply `bitcrush` per block for the retro toggle.
      - The stream callback accumulates a frames_played counter; the master time is
        frames_played / samplerate (optionally minus stream.latency) — the true DAC clock, which
        removes crystal drift and startup-offset guessing.
      - Import sounddevice LAZILY inside start() so the package imports without PortAudio present.
    """

    def __init__(self, path: str, samplerate: int = 44100, retro: bool = False) -> None:
        self.path = path
        self.samplerate = samplerate
        self.retro = retro
        self._frames_played = 0

    def start(self) -> None:
        raise NotImplementedError("Phase 4 — open sounddevice OutputStream; see PLAN.md")

    def elapsed(self) -> float:
        raise NotImplementedError("Phase 4 — frames_played / samplerate; see PLAN.md")

    def stop(self) -> None:
        raise NotImplementedError("Phase 4 — close the stream; see PLAN.md")
