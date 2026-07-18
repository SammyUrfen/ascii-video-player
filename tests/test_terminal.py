"""Unit test for the winsize struct decoder (the only tty-free piece of terminal.py)."""

from __future__ import annotations

import struct

from ascii_video_player import terminal


def test_parse_winsize_unpacks_fields() -> None:
    packed = struct.pack("HHHH", 24, 80, 640, 480)  # rows, cols, xpix, ypix
    size = terminal.parse_winsize(packed)
    assert size.rows == 24
    assert size.cols == 80
    assert size.xpix == 640
    assert size.ypix == 480


def test_parse_winsize_defaults_on_zero() -> None:
    size = terminal.parse_winsize(struct.pack("HHHH", 0, 0, 0, 0))
    assert size.cols == 80
    assert size.rows == 24
