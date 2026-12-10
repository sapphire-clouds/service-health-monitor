"""HTTP and TCP checks. A check never raises; every problem becomes a failed result."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    response_time_ms: float | None
    status_code: int | None = None
    error: str | None = None
