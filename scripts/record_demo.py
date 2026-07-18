#!/usr/bin/env python3
"""Record a README demo of the player into an asciinema v2 `.cast` (convert to GIF with `agg`).

The player takes over the terminal, so we can't just pipe it — we drive it on a pty and capture the
bytes it writes, with timestamps, into the asciinema cast format. There is no `--seek` flag, so we
pre-trim the clip with ffmpeg to start at an interesting moment. Sample clips are gitignored, so the
committed artifact is the rendered `.cast`/`.gif`, not the video.

    python scripts/record_demo.py                         # Bad Apple, mono ASCII -> docs/demo.cast
    python scripts/record_demo.py --clip clip.mp4 --start 0 --duration 8 --color truecolor
    agg docs/demo.cast docs/demo.gif                      # then convert (https://github.com/asciinema/agg)
"""

from __future__ import annotations

import argparse
import codecs
import fcntl
import json
import os
import pty
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

_PLAYER = [sys.executable, "-m", "ascii_video_player"]


def _gen_clip(path: str) -> None:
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
            "testsrc=size=480x360:rate=30:duration=12",
            "-pix_fmt",
            "yuv420p",
            path,
        ],
        check=True,
    )


def _trim(src: str, dst: str, start: float, duration: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start}",
            "-i",
            src,
            "-t",
            f"{duration}",
            "-an",
            dst,
        ],
        check=True,
    )


def record(
    clip: str, cast_path: str, cols: int, rows: int, duration: float, extra: list[str]
) -> None:
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    env = dict(os.environ, COLORTERM="truecolor", TERM="xterm-256color")
    proc = subprocess.Popen(
        [*_PLAYER, clip, "--no-audio", *extra],
        stdin=slave,
        stdout=slave,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    os.close(slave)

    events: list[list[object]] = []
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    capturing = threading.Event()
    capturing.set()
    t0 = time.monotonic()

    def reader() -> None:
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            if capturing.is_set():
                text = decoder.decode(data)
                if text:
                    events.append([round(time.monotonic() - t0, 4), "o", text])

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(duration)  # capture just the playback
    capturing.clear()  # stop before teardown so the cast ends on a real frame
    os.write(master, b"q")
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill()

    header = {
        "version": 2,
        "width": cols,
        "height": rows,
        "timestamp": int(time.time()),
        "env": {"TERM": "xterm-256color"},
    }
    with open(cast_path, "w", encoding="utf-8") as f:
        f.write(json.dumps(header) + "\n")
        for ev in events:
            f.write(json.dumps(ev) + "\n")
    print(f"wrote {cast_path}  ({len(events)} events, {cols}x{rows})")


def main() -> int:
    p = argparse.ArgumentParser(description="Record a player demo to an asciinema .cast")
    p.add_argument("--clip", default="test_videos/Bad_Apple.mp4")
    p.add_argument("--start", type=float, default=33.0, help="seconds into the clip to begin")
    p.add_argument("--duration", type=float, default=9.0)
    p.add_argument("--cols", type=int, default=100)
    p.add_argument("--rows", type=int, default=30)
    p.add_argument("--out", default="docs/demo.cast")
    p.add_argument("--color", default="mono", help="player --color value")
    args, extra = p.parse_known_args()

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        clip = os.path.join(td, "demo.mp4")
        if os.path.exists(args.clip):
            _trim(args.clip, clip, args.start, args.duration + 1.0)
        else:
            print(f"{args.clip} not found — using a synthetic testsrc clip")
            _gen_clip(clip)
        record(clip, args.out, args.cols, args.rows, args.duration, ["--color", args.color, *extra])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
