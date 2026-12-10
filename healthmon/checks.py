"""HTTP and TCP checks. A check never raises; every problem becomes a failed result."""

from __future__ import annotations

import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Collection
from dataclasses import dataclass

from healthmon import __version__

USER_AGENT = f"healthmon/{__version__}"


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    response_time_ms: float | None
    status_code: int | None = None
    error: str | None = None

    def summary(self) -> str:
        """Short text such as 'status=503 time=412ms error="unexpected status 503"'."""
        parts = []
        if self.status_code is not None:
            parts.append(f"status={self.status_code}")
        if self.response_time_ms is not None:
            parts.append(f"time={self.response_time_ms:.0f}ms")
        if self.error:
            parts.append(f'error="{self.error}"')
        return " ".join(parts)


def http_check(url: str, timeout: float, expected_status: Collection[int]) -> CheckResult:
    """Send a GET request and succeed only if the status code is expected."""
    start = time.perf_counter()
    try:
        status = _get_status(url, timeout)
    except Exception as exc:
        return CheckResult(ok=False, response_time_ms=_elapsed_ms(start), error=describe_error(exc, timeout))
    elapsed = _elapsed_ms(start)
    if status not in expected_status:
        return CheckResult(ok=False, response_time_ms=elapsed, status_code=status, error=f"unexpected status {status}")
    return CheckResult(ok=True, response_time_ms=elapsed, status_code=status)


def _get_status(url: str, timeout: float) -> int:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        # urlopen verifies TLS certificates with the system trust store by default.
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        # 4xx and 5xx responses are raised, but they are still valid answers.
        exc.close()
        return exc.code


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
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        exc = exc.reason
    if isinstance(exc, ssl.SSLError):
        return f"tls error: {exc.reason or exc}"
    if isinstance(exc, socket.gaierror):
        return f"dns lookup failed: {exc.strerror or exc}"
    if isinstance(exc, TimeoutError):
        return f"timed out after {timeout:g}s"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    return f"{type(exc).__name__}: {exc}"


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
