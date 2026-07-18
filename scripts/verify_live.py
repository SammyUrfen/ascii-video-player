#!/usr/bin/env python3
"""Headless live-verification harness for the terminal video player.

The unit suite (`pytest`) covers the pure core; this exercises the *live* path a terminal owns —
the playback loop, teardown, key controls, resize, and the audio process lifecycle — without a human
watching and without taking over your terminal. It drives `python -m ascii_video_player` through a
pseudo-terminal (pty) and asserts on the bytes the player actually emits. It makes its own tiny clip
with ffmpeg (testsrc + a sine tone), so it needs no committed media.

    python scripts/verify_live.py        # exits 0 iff every strict check passes

strict      one write per frame at ~source fps, single clear at startup (I4), clean teardown on q
            (exit 0) and Ctrl-C (exit 130) with cursor+alt restored (I6), no CLEAR_TO_EOL emitted
            while a color is active (the kitty/konsole margin-smear guard), the m/c/b toggles and
            up/down-arrow gamma both change the stream, SIGWINCH resize rebuilds geometry.
best-effort ffplay audio spawns, is SIGSTOP-paused by `space`, reaped on quit (needs a device).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

HOME = b"\x1b[H"
CLEAR = b"\x1b[2J"
CLEAR_EOL = b"\x1b[K"
RESET = b"\x1b[0m"
SHOW_CURSOR = b"\x1b[?25h"
LEAVE_ALT = b"\x1b[?1049l"
UP, DOWN = b"\x1b[A", b"\x1b[B"
FG = re.compile(rb"38;2;(\d+);(\d+);(\d+)")
HALF = "▀".encode()

_PLAYER = [sys.executable, "-m", "ascii_video_player"]


def gen_clip(path: str) -> None:
    """4 s, 320x240, 30 fps testsrc + a 440 Hz sine — the with-audio/CFR case (PLAN §7)."""
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=30:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            path,
        ],
        check=True,
    )


def mean_fg(frame: bytes) -> float:
    """Mean truecolor foreground channel value in a frame — a brightness proxy for the gamma A/B."""
    vals = [int(x) for t in FG.findall(frame) for x in t]
    return sum(vals) / len(vals) if vals else -1.0


def max_run(frame: bytes) -> int:
    """Longest run of printable ASCII (0x20..0x7e) — the rendered width in mono mode."""
    best = cur = 0
    for byte in frame:
        if 0x20 <= byte <= 0x7E:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def no_unreset_clear(data: bytes) -> bool:
    """True iff every CLEAR_TO_EOL is preceded by RESET (no bg color smeared into the margin)."""
    i = data.find(CLEAR_EOL)
    while i != -1:
        if data[i - len(RESET) : i] != RESET:
            return False
        i = data.find(CLEAR_EOL, i + 1)
    return True


def ffplay_pids(clip: str) -> list[str]:
    key = re.escape(os.path.basename(clip))
    r = subprocess.run(["pgrep", "-f", f"ffplay.*{key}"], capture_output=True, text=True)
    return [p for p in r.stdout.split() if p]


def proc_state(pid: str) -> str:
    r = subprocess.run(["ps", "-o", "state=", "-p", pid], capture_output=True, text=True)
    return r.stdout.strip()[:1] or "?"


class Session:
    """A player driven on a pty; `buf` accumulates everything it writes."""

    def __init__(self, clip: str, extra: list[str], cols: int = 100, rows: int = 30) -> None:
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = dict(os.environ, COLORTERM="truecolor", TERM="xterm-256color")
        self.proc = subprocess.Popen(
            [*_PLAYER, clip, *extra],
            stdin=slave,
            stdout=slave,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        os.close(slave)
        self.buf = bytearray()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                break
            if not data:
                break
            self.buf.extend(data)

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def press(self, key: bytes, times: int = 1, gap: float = 0.05) -> None:
        for _ in range(times):
            self.send(key)
            time.sleep(gap)

    def last_frame(self) -> bytes:
        segs = bytes(self.buf).split(HOME)
        return segs[-2] if len(segs) >= 2 else segs[-1]

    def quit_and_wait(self, via: str = "q") -> int:
        if via == "q":
            self.send(b"q")
        else:
            self.proc.send_signal(signal.SIGINT)
        try:
            rc = self.proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            rc = -9
        time.sleep(0.3)
        with contextlib.suppress(OSError):
            os.close(self.master)
        return rc


def main() -> int:
    if not shutil.which("ffmpeg"):
        print("ffmpeg not on PATH — cannot generate the test clip; skipping.")
        return 0

    results: list[tuple[bool, bool, str]] = []  # (strict?, ok, label)

    def check(strict: bool, ok: bool, label: str) -> None:
        results.append((strict, ok, label))

    with tempfile.TemporaryDirectory() as td:
        clip = os.path.join(td, "clip.mp4")
        gen_clip(clip)

        # --- silent path: fps / I4 / margin guard / teardown on 'q' ---
        s = Session(clip, ["--no-audio"])
        time.sleep(3.0)
        fps = bytes(s.buf).count(HOME) / 3.0
        clears = bytes(s.buf).count(CLEAR)
        margin_ok = no_unreset_clear(bytes(s.buf))
        rc = s.quit_and_wait("q")
        tail = bytes(s.buf)[-64:]
        check(True, 12.0 <= fps <= 31.0, f"fps ~source, drop-to-clock ({fps:.1f})")
        check(True, clears == 1, f"single clear at startup / I4 ({clears})")
        check(True, margin_ok, "no CLEAR_TO_EOL while colored / margin-smear guard")
        check(True, rc == 0, f"quit 'q' exits 0 ({rc})")
        check(True, SHOW_CURSOR in tail and LEAVE_ALT in tail, "teardown restores cursor+alt / I6")

        # --- teardown on SIGINT ---
        s = Session(clip, ["--no-audio"])
        time.sleep(1.0)
        rc = s.quit_and_wait("sigint")
        tail = bytes(s.buf)[-64:]
        check(True, rc == 130, f"Ctrl-C exits 130 ({rc})")
        check(True, SHOW_CURSOR in tail and LEAVE_ALT in tail, "teardown on SIGINT / I6")

        # --- controls: gamma A/B first (still truecolor), then b / c / m ---
        s = Session(clip, ["--no-audio"])
        time.sleep(1.2)
        check(True, b"48;2;" not in s.last_frame(), "default: colored-cell background OFF")
        s.press(b" ")  # pause -> freeze so only gamma varies between captures
        time.sleep(0.3)
        base = mean_fg(s.last_frame())
        s.press(UP, 6)
        time.sleep(0.4)
        up = mean_fg(s.last_frame())
        check(True, base > 0 and up > base + 3, f"up-arrow brightens ({base:.0f}->{up:.0f})")
        s.press(DOWN, 12)
        time.sleep(0.4)
        down = mean_fg(s.last_frame())
        check(True, 0 <= down < base - 3, f"down-arrow darkens ({up:.0f}->{down:.0f})")
        s.press(b" ")  # unpause
        time.sleep(0.3)
        s.press(b"b")
        time.sleep(0.5)
        check(True, b"48;2;" in s.last_frame(), "'b' turns colored background ON")
        s.press(b"c")
        time.sleep(0.5)
        check(True, b"38;5;" in s.last_frame(), "'c' cycles to 256-color")
        s.press(b"m")
        time.sleep(0.8)
        check(True, HALF in s.last_frame(), "'m' switches to half-block (▀)")
        s.quit_and_wait("q")

        # --- resize: SIGWINCH rebuilds geometry (100 -> 50 cols) ---
        s = Session(clip, ["--no-audio", "--color", "mono"], cols=100, rows=30)
        time.sleep(1.2)
        w_before = max_run(s.last_frame())
        fcntl.ioctl(s.master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 50, 0, 0))
        s.proc.send_signal(signal.SIGWINCH)
        time.sleep(1.2)
        w_after = max_run(s.last_frame())
        s.quit_and_wait("q")
        check(True, w_before > w_after + 10, f"resize shrinks render ({w_before}->{w_after} cols)")

        # --- audio lifecycle (best-effort: needs ffplay + an audio device) ---
        if shutil.which("ffplay"):
            s = Session(clip, [])  # audio ON
            time.sleep(1.5)
            pids = ffplay_pids(clip)
            spawned = len(pids) >= 1
            paused_stopped = False
            if spawned:
                s.press(b" ")  # pause -> SIGSTOP ffplay
                time.sleep(0.5)
                paused_stopped = proc_state(pids[0]) == "T"
                s.press(b" ")  # resume
                time.sleep(0.3)
            s.quit_and_wait("q")
            time.sleep(0.5)
            reaped = not ffplay_pids(clip)
            check(False, spawned, "audio: ffplay spawned during playback")
            check(False, spawned and paused_stopped, "audio: 'space' SIGSTOP-pauses ffplay")
            check(False, spawned and reaped, "audio: ffplay reaped on quit")
        else:
            print("(ffplay missing — skipping audio lifecycle checks)")

    strict_fail = 0
    for strict, ok, label in results:
        tag = "PASS" if ok else ("FAIL" if strict else "warn")
        print(f"  [{tag}] {label}")
        if strict and not ok:
            strict_fail += 1
    n_strict = sum(1 for strict, _, _ in results if strict)
    tail = "" if strict_fail == 0 else f" — {strict_fail} FAILED"
    print(f"\n{n_strict - strict_fail}/{n_strict} strict checks passed{tail}")
    return 1 if strict_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
