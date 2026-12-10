"""Runs one worker thread per service until asked to stop."""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable, Sequence

from healthmon.checks import CheckResult, http_check, tcp_check
from healthmon.config import ServiceConfig
from healthmon.state import Notifier, ServiceTracker

logger = logging.getLogger("healthmon")

MAX_STAGGER_STEP = 0.5
# Grace period for workers to finish after the stop event, on top of the longest check timeout.
SHUTDOWN_GRACE_SECONDS = 2.0


def run_check(service: ServiceConfig) -> CheckResult:
    if service.type == "http":
        return http_check(service.url, service.timeout_seconds, service.expected_status)
    return tcp_check(service.host, service.port, service.timeout_seconds)


class Monitor:
    def __init__(
        self,
        services: Sequence[ServiceConfig],
        notifier: Notifier,
        log_successes: bool = False,
        stagger_window: float = 5.0,
        check: Callable[[ServiceConfig], CheckResult] = run_check,
    ) -> None:
        self.services = list(services)
        self.notifier = notifier
        self.log_successes = log_successes
        self.stagger_window = stagger_window
        self.check = check
        self.stop_event = threading.Event()

    def run(self) -> None:
        """Start the workers and block until stop() is called."""
        threads = self._start_workers()
        logger.info("healthmon started, monitoring %d service(s)", len(self.services))
        # A short timeout keeps the main thread responsive to Ctrl+C on Windows.
        while not self.stop_event.wait(0.5):
            pass
        logger.info("shutting down")
        deadline = time.monotonic() + max(s.timeout_seconds for s in self.services) + SHUTDOWN_GRACE_SECONDS
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        logger.info("healthmon stopped")

    def stop(self) -> None:
        self.stop_event.set()

    def _start_workers(self) -> list[threading.Thread]:
        step = min(MAX_STAGGER_STEP, self.stagger_window / len(self.services))
        threads = []
        for index, service in enumerate(self.services):
            tracker = ServiceTracker(service, self.notifier, log_successes=self.log_successes)
            # Daemon threads, so a check stuck past its timeout cannot keep the process alive.
            thread = threading.Thread(
                target=self._work, args=(service, tracker, index * step), name=f"check-{service.name}", daemon=True
            )
            thread.start()
            threads.append(thread)
        return threads

    def _work(self, service: ServiceConfig, tracker: ServiceTracker, start_delay: float) -> None:
        if self.stop_event.wait(start_delay):
            return
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                tracker.record(self.check(service))
            except Exception:
                logger.exception("unexpected error while checking %s, will try again next interval", service.name)
            elapsed = time.monotonic() - started
            self.stop_event.wait(max(0.0, service.interval_seconds - elapsed))


def install_signal_handlers(stop: Callable[[], None]) -> None:
    """Call stop() on SIGINT (Ctrl+C) or SIGTERM (systemctl stop). Must run in the main thread."""

    def handle(signum: int, frame: object) -> None:
        logger.info("received %s", signal.Signals(signum).name)
        stop()

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)
