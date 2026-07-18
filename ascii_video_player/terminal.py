"""Terminal control: size, alt-screen/cbreak setup, SIGWINCH, non-blocking keys, safe teardown.

The teardown is the footgun: if you exit without restoring termios and leaving the alt buffer, you
hand the user back a broken shell. `ManagedTerminal.cleanup` is idempotent and reachable from the
context manager, atexit, and signal handlers — all of them (DESIGN.md §3c).

`parse_winsize` is unit-tested. The rest needs a real tty, so it is verified live in Phase 1, not
by unit tests — do not claim it "works" until it has been run in a terminal.
"""

from __future__ import annotations

import atexit
import contextlib
import fcntl
import os
import select
import signal
import struct
import sys
import termios
import threading
import tty
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType, TracebackType
from typing import Any, Literal

from ascii_video_player.constants import (
    CLEAR_SCREEN,
    CURSOR_HOME,
    ENTER_ALT_SCREEN,
    HIDE_CURSOR,
    LEAVE_ALT_SCREEN,
    RESET_SGR,
    SHOW_CURSOR,
)

# What signal.signal() accepts and returns (a previous handler we can restore verbatim).
SignalHandler = Callable[[int, FrameType | None], object] | int | signal.Handlers | None


@dataclass(frozen=True)
class TermSize:
    cols: int
    rows: int
    xpix: int  # pixel width, 0 if the terminal doesn't report it
    ypix: int


def parse_winsize(packed: bytes) -> TermSize:
    """Decode the 8-byte struct winsize (rows, cols, xpix, ypix) from a TIOCGWINSZ ioctl."""
    rows, cols, xpix, ypix = struct.unpack("HHHH", packed)
    return TermSize(cols=cols or 80, rows=rows or 24, xpix=xpix, ypix=ypix)


def get_terminal_size(fd: int) -> TermSize:
    """Query the live terminal size via ioctl(TIOCGWINSZ).

    We deliberately do NOT use shutil.get_terminal_size(): it consults $COLUMNS/$LINES first and can
    return a stale fixed size when those are exported, defeating live resize (DESIGN.md §3c).
    """
    try:
        packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
    except OSError:
        return TermSize(cols=80, rows=24, xpix=0, ypix=0)
    return parse_winsize(packed)


class ManagedTerminal:
    """Owns the terminal for the duration of playback; restores it on every exit path.

    Use as a context manager. Enters the alt screen, hides the cursor, and puts the input tty in
    cbreak mode (ISIG kept ON so Ctrl-C still raises KeyboardInterrupt — a guaranteed escape hatch;
    raw mode would trap the user if the quit key broke). SIGWINCH flips `resized`; the render loop
    checks it (never re-render inside a signal handler — DESIGN.md §3c).
    """

    def __init__(self) -> None:
        self.in_fd = sys.stdin.fileno()
        self.out_fd = sys.stdout.fileno()
        self.resized = False
        self._saved_termios: list[Any] | None = None
        self._prev_winch: SignalHandler = None
        self._prev_term: SignalHandler = None
        self._cleaned = False

    def __enter__(self) -> ManagedTerminal:
        self._saved_termios = termios.tcgetattr(self.in_fd)
        tty.setcbreak(self.in_fd)
        os.write(
            self.out_fd,
            (ENTER_ALT_SCREEN + HIDE_CURSOR + CLEAR_SCREEN + CURSOR_HOME).encode(),
        )
        # Signals only reach the main thread; install handlers there. Keep them idempotent.
        if threading.current_thread() is threading.main_thread():
            self._prev_winch = signal.signal(signal.SIGWINCH, self._on_winch)
            self._prev_term = signal.signal(signal.SIGTERM, self._on_term)
        atexit.register(self.cleanup)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        self.cleanup()
        return False  # never swallow exceptions

    def _on_winch(self, signum: int, frame: FrameType | None) -> None:
        self.resized = True  # ONLY set a flag — no I/O in a signal handler

    def _on_term(self, signum: int, frame: FrameType | None) -> None:
        self.cleanup()
        raise SystemExit(128 + signum)

    def size(self) -> TermSize:
        return get_terminal_size(self.out_fd)

    def write(self, data: bytes) -> None:
        """One frame = one os.write: the emulator renders it atomically (no tearing)."""
        os.write(self.out_fd, data)

    def poll_key(self, timeout: float = 0.0) -> bytes | None:
        """Non-blocking read of one keypress; None if nothing is ready within `timeout`.

        Arrow/function keys are escape sequences (Up = ESC `[` `A`). After an ESC we read exactly
        one sequence — ESC + `[`/`O` introducer + bytes up to a 0x40..0x7e final — and leave any
        further buffered keys for the next poll, so a held key steps once per frame, not merged.
        """
        ready, _, _ = select.select([self.in_fd], [], [], timeout)
        if not ready:
            return None
        data = os.read(self.in_fd, 1)
        if not data:
            return None
        if data == b"\x1b" and select.select([self.in_fd], [], [], 0.0)[0]:
            intro = os.read(self.in_fd, 1)
            data += intro
            if intro in (b"[", b"O"):
                while len(data) < 8 and select.select([self.in_fd], [], [], 0.0)[0]:
                    more = os.read(self.in_fd, 1)
                    if not more:
                        break
                    data += more
                    if 0x40 <= more[0] <= 0x7E:  # CSI/SS3 final byte terminates the sequence
                        break
        return data

    def cleanup(self) -> None:
        """Idempotent restore: termios, cursor, alt buffer, signal handlers. Safe to call twice."""
        if self._cleaned:
            return
        self._cleaned = True
        if threading.current_thread() is threading.main_thread():
            try:
                if self._prev_winch is not None:
                    signal.signal(signal.SIGWINCH, self._prev_winch)
                if self._prev_term is not None:
                    signal.signal(signal.SIGTERM, self._prev_term)
            except (ValueError, OSError):
                pass
        if self._saved_termios is not None:
            with contextlib.suppress(termios.error, OSError):
                termios.tcsetattr(self.in_fd, termios.TCSADRAIN, self._saved_termios)
        with contextlib.suppress(OSError):
            os.write(self.out_fd, (SHOW_CURSOR + LEAVE_ALT_SCREEN + RESET_SGR).encode())


def managed_terminal() -> ManagedTerminal:
    """Convenience factory: `with managed_terminal() as term: ...`."""
    return ManagedTerminal()
