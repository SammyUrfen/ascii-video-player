"""Video decode: spawn ffmpeg, read raw rgb24 frames, feed a bounded producer queue.

The load-bearing correctness rule lives here: a pipe read() may return FEWER than the requested
bytes, so `read_exact` loops until a full frame is assembled — a short read that is treated as a
whole frame desyncs every subsequent frame (colors smear diagonally). See DESIGN.md §2/§6.

`build_ffmpeg_cmd` and `read_exact` are pure and unit-tested; `iter_frames`/`start_producer` are
covered by an ffmpeg-gated integration test.
"""

from __future__ import annotations

import queue
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO

import numpy as np
from numpy.typing import NDArray

# How many decoded frames may sit in the producer queue. ~12 frames ≈ 0.4 s at 30 fps — enough to
# absorb decode/render jitter without hoarding memory or latency (DESIGN.md §2).
DEFAULT_QUEUE_SIZE: int = 12


def build_ffmpeg_cmd(
    path: str,
    pix_w: int,
    pix_h: int,
    target_fps: float | None = None,
    start_s: float = 0.0,
) -> list[str]:
    """Build the ffmpeg argv that decodes `path` and pipes rgb24 frames of size pix_w×pix_h.

    The scale filter shrinks the frame INSIDE the decode process, so only ~pix_w*pix_h*3 bytes
    cross the pipe instead of the full-resolution frame — the single biggest throughput win
    (DESIGN.md §2). `-an` drops audio (handled by a separate pipeline). When target_fps is set we
    prepend an `fps` filter to force CFR before scaling, taming VFR sources (DESIGN.md §6).

    `start_s` seeks before decoding (used to restart at the current position after a resize). It is
    placed BEFORE `-i` for fast keyframe-accurate input seeking; the landing frame may be the
    nearest preceding keyframe, which is fine for a resize hiccup (DESIGN.md §3c).
    """
    vf = f"scale={pix_w}:{pix_h}:flags=area"
    if target_fps is not None:
        vf = f"fps={target_fps},{vf}"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start_s > 0.0:
        cmd += ["-ss", f"{start_s:.3f}"]
    cmd += ["-i", path, "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    return cmd


def read_exact(stream: IO[bytes], n: int) -> bytes | None:
    """Read exactly `n` bytes from `stream`, looping over partial reads.

    Returns None at end-of-stream (including a truncated final frame, which we discard rather than
    render partially). NEVER returns fewer than `n` bytes on success.
    """
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def iter_frames(
    path: str,
    pix_w: int,
    pix_h: int,
    target_fps: float | None = None,
    start_s: float = 0.0,
) -> Iterator[NDArray[np.uint8]]:
    """Yield decoded frames as read-only (pix_h, pix_w, 3) uint8 arrays until the video ends.

    The array views ffmpeg's pipe buffer (np.frombuffer → zero-copy, read-only); copy it if you
    need to mutate. Always cleans up the ffmpeg child on exhaustion or if the caller stops early.
    """
    frame_size = pix_w * pix_h * 3
    # stderr -> DEVNULL on purpose: the player owns the terminal (alt screen + cbreak), so ffmpeg
    # must never write to it. probe_video already validated the file up front, so the only thing
    # ffmpeg emits here is a teardown "Broken pipe" when we stop reading — a false alarm that would
    # otherwise splatter onto the restored shell (DESIGN.md §3c clean teardown).
    proc = subprocess.Popen(
        build_ffmpeg_cmd(path, pix_w, pix_h, target_fps, start_s),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=frame_size,
    )
    if proc.stdout is None:  # pragma: no cover - PIPE always yields a pipe
        raise RuntimeError("ffmpeg did not open a stdout pipe")
    try:
        while True:
            raw = read_exact(proc.stdout, frame_size)
            if raw is None:
                break
            yield np.frombuffer(raw, dtype=np.uint8).reshape(pix_h, pix_w, 3)
    finally:
        proc.stdout.close()
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()


@dataclass
class ProducerHandle:
    """Handle to a running decode thread. `stop` requests shutdown; drain `queue` until None."""

    thread: threading.Thread
    queue: queue.Queue[NDArray[np.uint8] | None]
    stop: threading.Event


def start_producer(
    path: str,
    pix_w: int,
    pix_h: int,
    target_fps: float | None = None,
    start_s: float = 0.0,
    maxsize: int = DEFAULT_QUEUE_SIZE,
) -> ProducerHandle:
    """Start a daemon thread that decodes frames into a bounded queue and terminates with a None.

    The queue provides natural backpressure: when full, the producer parks so ffmpeg is throttled
    to playback speed. The GIL is a non-issue — ffmpeg runs in a separate process and pipe reads
    release the GIL (DESIGN.md §2). Set `stop` to request an early, prompt shutdown. `start_s` seeks
    to a position first (used when restarting after a resize).
    """
    q: queue.Queue[NDArray[np.uint8] | None] = queue.Queue(maxsize=maxsize)
    stop = threading.Event()

    def _run() -> None:
        try:
            for frame in iter_frames(path, pix_w, pix_h, target_fps, start_s):
                # Park on a full queue but wake periodically to honor an early stop request.
                while not stop.is_set():
                    try:
                        q.put(frame, timeout=0.2)
                        break
                    except queue.Full:
                        continue
                else:
                    break
        finally:
            q.put(None)  # EOF sentinel — the render loop stops when it sees this

    thread = threading.Thread(target=_run, name="decode-producer", daemon=True)
    thread.start()
    return ProducerHandle(thread=thread, queue=q, stop=stop)
