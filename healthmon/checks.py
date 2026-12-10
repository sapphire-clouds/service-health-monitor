"""HTTP and TCP checks. A check never raises; every problem becomes a failed result."""

from __future__ import annotations

import socket
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    response_time_ms: float | None
    status_code: int | None = None
    error: str | None = None


def tcp_check(host: str, port: int, timeout: float) -> CheckResult:
    """Open a TCP connection to host:port and close it again."""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except Exception as exc:
        return CheckResult(ok=False, response_time_ms=_elapsed_ms(start), error=describe_error(exc, timeout))
    return CheckResult(ok=True, response_time_ms=_elapsed_ms(start))


def describe_error(exc: BaseException, timeout: float) -> str:
    """Turn a network exception into a short, readable reason."""
    if isinstance(exc, socket.gaierror):
        return f"dns lookup failed: {exc.strerror or exc}"
    if isinstance(exc, TimeoutError):
        return f"timed out after {timeout:g}s"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    return f"{type(exc).__name__}: {exc}"


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
