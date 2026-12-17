"""Mirrors everything a search prints (Python prints, tqdm bars, crux output) into the chat.

The packaged .app has no visible terminal, so its progress is invisible. While a
search runs, file descriptors 1 and 2 are pointed at a pipe. A reader thread
forwards each chunk both to the original terminal (so `python3 main.py` in VS Code
still shows it) and to a LogStream signal that the chat's log card listens to.
Because this works at the fd level, output from subprocesses (crux) is captured too.
"""

import os
import re
import select
import sys
import threading

from PyQt6.QtCore import QObject, pyqtSignal

# \r ends a progress update (tqdm rewrites its bar in place), \n ends a normal line.
_LINE_END = re.compile(r"\r\n|\r|\n")

# Metal reports GPU out-of-memory only as text on stderr, not as a Python exception: the search
# keeps going and silently writes garbage scores (Percolator then fails on them). Set by the
# reader thread whenever that text passes through; the runners check it after a search.
_MPS_OOM_MARKERS = ("kIOGPUCommandBufferCallbackErrorOutOfMemory", "Insufficient Memory")
mps_oom_seen = threading.Event()


class LogStream(QObject):
    # text, progress: True when this text should replace the current progress line
    line_written = pyqtSignal(str, bool)


def _dup_or_devnull(fd: int) -> int:
    # In a windowed .app, the original stdout/stderr fds may not be valid.
    try:
        return os.dup(fd)
    except OSError:
        return os.open(os.devnull, os.O_WRONLY)


def _forward(read_fd: int, terminal_fd: int, stream: LogStream, stop: threading.Event) -> None:
    # Poll instead of blocking on read(): a child process that inherited the pipe
    # could keep it open after the search returns, so EOF is not reliable.
    pending = ""
    while True:
        ready, _, _ = select.select([read_fd], [], [], 0.1)
        if not ready:
            if stop.is_set():
                break
            continue
        chunk = os.read(read_fd, 4096)
        if not chunk:
            break
        try:
            os.write(terminal_fd, chunk)
        except OSError:
            pass  # no terminal to mirror to (e.g. launched from Finder)
        pending += chunk.decode("utf-8", errors="replace")
        if any(marker in pending for marker in _MPS_OOM_MARKERS):
            mps_oom_seen.set()

        position = 0
        for match in _LINE_END.finditer(pending):
            stream.line_written.emit(pending[position:match.start()], match.group() == "\r")
            position = match.end()
        pending = pending[position:]

    if pending:
        stream.line_written.emit(pending, False)


def run_captured(stream: LogStream, fn, *args, before=None, **kwargs):
    """Call fn while routing fds 1/2 (and sys.stdout/stderr) through the log stream.
    `before`, if given, is called first (also captured, also off the UI thread)."""
    terminal_out = _dup_or_devnull(1)
    terminal_err = _dup_or_devnull(2)
    read_fd, write_fd = os.pipe()
    os.dup2(write_fd, 1)
    os.dup2(write_fd, 2)
    os.close(write_fd)

    previous_stdout, previous_stderr = sys.stdout, sys.stderr
    sys.stdout = open(1, "w", buffering=1, encoding="utf-8", errors="replace", closefd=False)  # noqa: SIM115
    sys.stderr = open(2, "w", buffering=1, encoding="utf-8", errors="replace", closefd=False)  # noqa: SIM115

    stop = threading.Event()
    reader = threading.Thread(target=_forward, args=(read_fd, terminal_out, stream, stop), daemon=True)
    reader.start()
    try:
        if before:
            before()
        return fn(*args, **kwargs)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        sys.stdout, sys.stderr = previous_stdout, previous_stderr
        # Put the real terminal back on fds 1 and 2, then tell the reader to drain
        # what is left and stop. It does not wait for EOF (see _forward).
        os.dup2(terminal_out, 1)
        os.dup2(terminal_err, 2)
        stop.set()
        reader.join(timeout=5)
        os.close(read_fd)
        os.close(terminal_out)
        os.close(terminal_err)
