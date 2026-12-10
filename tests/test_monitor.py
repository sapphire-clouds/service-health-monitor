import logging
import signal
import threading
import time

import pytest

from healthmon.checks import CheckResult
from healthmon.config import ServiceConfig
from healthmon.monitor import Monitor, install_signal_handlers, run_check

OK = CheckResult(ok=True, response_time_ms=1.0)
FAIL = CheckResult(ok=False, response_time_ms=1.0, error="connection refused")


def service(name, interval=0.1, timeout=0.05, threshold=3):
    return ServiceConfig(
        name=name,
        type="tcp",
        interval_seconds=interval,
        timeout_seconds=timeout,
        failure_threshold=threshold,
        host="127.0.0.1",
        port=1,
    )


class RecordingNotifier:
    def __init__(self):
        self.sent = []

    def send(self, notification):
        self.sent.append(notification)


class CallLog:
    """A fake check that records when each service was checked."""

    def __init__(self, result=OK):
        self.result = result
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, svc):
        with self.lock:
            self.calls.append((svc.name, time.monotonic()))
        return self.result

    def times(self, name):
        with self.lock:
            return [t for n, t in self.calls if n == name]


def run_for(monitor, seconds):
    thread = threading.Thread(target=monitor.run)
    thread.start()
    time.sleep(seconds)
    monitor.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_each_service_is_checked_repeatedly():
    check = CallLog()
    monitor = Monitor([service("a"), service("b")], RecordingNotifier(), stagger_window=0, check=check)
    run_for(monitor, 0.55)
    assert len(check.times("a")) >= 4
    assert len(check.times("b")) >= 4


def test_services_use_their_own_interval():
    check = CallLog()
    services = [service("fast", interval=0.1), service("slow", interval=10, timeout=1)]
    monitor = Monitor(services, RecordingNotifier(), stagger_window=0, check=check)
    run_for(monitor, 0.55)
    assert len(check.times("fast")) >= 4
    assert len(check.times("slow")) == 1


def test_hanging_service_does_not_delay_others():
    release = threading.Event()
    fast_calls = CallLog()

    def check(svc):
        if svc.name == "hanging":
            release.wait()
            return FAIL
        return fast_calls(svc)

    monitor = Monitor([service("hanging"), service("fast")], RecordingNotifier(), stagger_window=0, check=check)
    try:
        run_for(monitor, 0.55)
    finally:
        release.set()
    assert len(fast_calls.times("fast")) >= 4


def test_start_times_are_staggered():
    check = CallLog()
    services = [service(name, interval=5, timeout=1) for name in ("a", "b", "c")]
    monitor = Monitor(services, RecordingNotifier(), stagger_window=0.6, check=check)
    run_for(monitor, 0.7)
    first = [check.times(name)[0] for name in ("a", "b", "c")]
    assert first[1] - first[0] >= 0.15
    assert first[2] - first[1] >= 0.15


def test_stop_is_prompt_even_with_long_interval():
    check = CallLog()
    monitor = Monitor([service("a", interval=60, timeout=5)], RecordingNotifier(), stagger_window=0, check=check)
    thread = threading.Thread(target=monitor.run)
    thread.start()
    time.sleep(0.2)
    stopped_at = time.monotonic()
    monitor.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert time.monotonic() - stopped_at < 1.5


def test_stop_does_not_wait_forever_for_a_hung_check():
    release = threading.Event()

    def check(svc):
        release.wait()
        return OK

    monitor = Monitor([service("hung", interval=1, timeout=0.2)], RecordingNotifier(), stagger_window=0, check=check)
    try:
        thread = threading.Thread(target=monitor.run)
        thread.start()
        time.sleep(0.2)
        stopped_at = time.monotonic()
        monitor.stop()
        thread.join(timeout=10)
        assert time.monotonic() - stopped_at < 3.5
    finally:
        release.set()


def test_worker_survives_unexpected_exception(caplog):
    caplog.set_level(logging.ERROR, logger="healthmon")
    calls = []

    def check(svc):
        calls.append(svc.name)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return OK

    monitor = Monitor([service("a")], RecordingNotifier(), stagger_window=0, check=check)
    run_for(monitor, 0.35)
    assert len(calls) >= 2
    assert any("unexpected error while checking a" in r.getMessage() for r in caplog.records)


def test_failing_service_sends_one_alert_through_tracker():
    notifier = RecordingNotifier()
    monitor = Monitor([service("a", threshold=2)], notifier, stagger_window=0, check=CallLog(FAIL))
    run_for(monitor, 0.55)
    assert len(notifier.sent) == 1
    assert notifier.sent[0].service.name == "a"


def test_run_logs_start_and_shutdown(caplog):
    caplog.set_level(logging.INFO, logger="healthmon")
    monitor = Monitor([service("a")], RecordingNotifier(), stagger_window=0, check=CallLog())
    run_for(monitor, 0.1)
    messages = [r.getMessage() for r in caplog.records]
    assert "healthmon started, monitoring 1 service(s)" in messages
    assert "healthmon stopped" in messages


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signal_handlers_call_stop(signum):
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    stopped = threading.Event()
    try:
        install_signal_handlers(stopped.set)
        signal.getsignal(signum)(signum, None)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    assert stopped.is_set()


def test_run_check_uses_tcp_check_for_tcp_services(tcp_listener):
    svc = ServiceConfig("db", "tcp", 30, 2, 3, host="127.0.0.1", port=tcp_listener)
    assert run_check(svc).ok is True


def test_run_check_uses_http_check_for_http_services(http_server):
    svc = ServiceConfig("web", "http", 30, 2, 3, url=f"{http_server}/error", expected_status=(500,))
    result = run_check(svc)
    assert result.ok is True
    assert result.status_code == 500
