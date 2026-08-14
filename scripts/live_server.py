"""
Shared helper for running the mock_bank app as a background process.

Used by every script/agent milestone that needs a live target to drive
(this manual Playwright script now; the LLM agent loop and replay engine
later) so the start/stop/reset logic is written once instead of copy-pasted
per script.
"""

from __future__ import annotations

import contextlib
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8000


@contextlib.contextmanager
def running_mock_bank(port: int = DEFAULT_PORT, reset: bool = True):
    """Start `uvicorn mock_bank.app:app` in a subprocess, wait until it
    answers, optionally reset it to clean seed data, yield the base URL,
    and terminate the process on exit (including on exception)."""
    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "mock_bank.app:app", "--port", str(port)],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_server(base_url)
        if reset:
            _post(f"{base_url}/admin/reset")
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _wait_for_server(base_url: str, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"{base_url}/login", timeout=1)
            return
        except (urllib.error.URLError, ConnectionError) as exc:
            last_error = exc
            time.sleep(0.2)
    raise RuntimeError(f"mock_bank server did not become ready at {base_url}") from last_error


def _post(url: str, data: bytes = b"") -> None:
    headers = {"Content-Type": "application/x-www-form-urlencoded"} if data else {}
    request = urllib.request.Request(url, data=data, method="POST", headers=headers)
    urllib.request.urlopen(request, timeout=5)


def set_fault_mode(base_url: str, mode: str) -> None:
    """Toggles the mock app's fault-injection side channel (see
    mock_bank/app.py FAULT_MODES). Used by test/demo scripts to
    deterministically reproduce a runtime condition (slow load, app
    error, unexpected dialog, ...) before replaying against it — never
    called by the agent or replay engine themselves."""
    _post(f"{base_url}/admin/fault", data=f"mode={mode}".encode())
