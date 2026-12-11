"""Cancellable background work."""
from __future__ import annotations

import subprocess
import threading


class Cancelled(Exception):
    """The user pressed Stop."""


def run(cmd: list[str], timeout: float = 30, cancel: threading.Event | None = None) -> subprocess.CompletedProcess:
    """Like subprocess.run(capture_output=True, text=True), but the process is killed as soon as
    `cancel` is set. Raises Cancelled, or subprocess.TimeoutExpired after `timeout` seconds."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    waited = 0.0
    while True:
        try:
            out, err = proc.communicate(timeout=0.1)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            waited += 0.1
            if cancel is not None and cancel.is_set():
                proc.kill()
                proc.communicate()
                raise Cancelled()
            if waited >= timeout:
                proc.kill()
                proc.communicate()
                raise subprocess.TimeoutExpired(cmd, timeout)


def check(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()
