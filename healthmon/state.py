"""Per-service state: counts consecutive failures and decides when to send alerts."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from healthmon.checks import CheckResult
from healthmon.config import ServiceConfig

logger = logging.getLogger("healthmon")


@dataclass(frozen=True)
class Alert:
    service: ServiceConfig
    failures: int
    first_failure_at: datetime
    last_error: str
    last_response_time_ms: float | None

    kind = "alert"


@dataclass(frozen=True)
class Recovery:
    service: ServiceConfig
    down_since: datetime
    recovered_at: datetime

    kind = "recovery"

    @property
    def duration(self) -> timedelta:
        return self.recovered_at - self.down_since


Notification = Alert | Recovery


class Notifier(Protocol):
    def send(self, notification: Notification) -> None:
        """Deliver the notification, raising an exception if it could not be sent."""


def local_now() -> datetime:
    return datetime.now().astimezone()


class ServiceTracker:
    """Tracks one service. Not thread safe: each worker owns its own tracker."""

    def __init__(
        self,
        service: ServiceConfig,
        notifier: Notifier,
        clock: Callable[[], datetime] = local_now,
        log_successes: bool = False,
    ) -> None:
        self.service = service
        self.notifier = notifier
        self.clock = clock
        self.log_successes = log_successes
        self.consecutive_failures = 0
        self.is_down = False
        self.first_failure_at: datetime | None = None
        # Only the latest unsent state change is kept, so a long mail outage cannot pile up emails.
        self.pending: Notification | None = None

    def record(self, result: CheckResult) -> None:
        """Update the state with a check result, then send any pending email."""
        if result.ok:
            self._record_success(result)
        else:
            self._record_failure(result)
        if self.pending is not None:
            self._send_pending()

    def _record_success(self, result: CheckResult) -> None:
        level = logging.INFO if self.log_successes else logging.DEBUG
        logger.log(level, "%s %s OK%s", self.service.name, self.service.type, _result_details(result))
        self.consecutive_failures = 0
        if self.is_down:
            self.is_down = False
            recovery = Recovery(self.service, down_since=self.first_failure_at, recovered_at=self.clock())
            logger.info("%s RECOVERED after %s of downtime", self.service.name, format_duration(recovery.duration))
            self._replace_pending(recovery)

    def _record_failure(self, result: CheckResult) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures == 1:
            self.first_failure_at = self.clock()
        logger.warning(
            "%s %s FAIL %d/%d%s",
            self.service.name,
            self.service.type,
            self.consecutive_failures,
            self.service.failure_threshold,
            _result_details(result),
        )
        if not self.is_down and self.consecutive_failures >= self.service.failure_threshold:
            self.is_down = True
            logger.error("%s is DOWN after %d consecutive failures", self.service.name, self.consecutive_failures)
            alert = Alert(
                self.service,
                failures=self.consecutive_failures,
                first_failure_at=self.first_failure_at,
                last_error=result.error or "",
                last_response_time_ms=result.response_time_ms,
            )
            self._replace_pending(alert)

    def _replace_pending(self, notification: Notification) -> None:
        if self.pending is not None:
            logger.warning("dropping unsent %s email for %s", self.pending.kind, self.service.name)
        self.pending = notification

    def _send_pending(self) -> None:
        try:
            self.notifier.send(self.pending)
        except Exception as exc:
            logger.error(
                "could not send %s email for %s: %s (will retry on next check)",
                self.pending.kind,
                self.service.name,
                exc,
            )
            return
        logger.info("sent %s email for %s", self.pending.kind, self.service.name)
        self.pending = None


def _result_details(result: CheckResult) -> str:
    parts = []
    if result.status_code is not None:
        parts.append(f"status={result.status_code}")
    if result.response_time_ms is not None:
        parts.append(f"time={result.response_time_ms:.0f}ms")
    if result.error:
        parts.append(f'error="{result.error}"')
    return "".join(f" {part}" for part in parts)


def format_duration(duration: timedelta) -> str:
    """Format a duration as e.g. '1h 2m 5s', dropping leading zero units."""
    seconds = int(duration.total_seconds())
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    units = [(days, "d"), (hours, "h"), (minutes, "m"), (seconds, "s")]
    while len(units) > 1 and units[0][0] == 0:
        units.pop(0)
    return " ".join(f"{value}{unit}" for value, unit in units)
