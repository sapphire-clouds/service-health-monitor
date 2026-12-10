import logging
from datetime import datetime, timedelta, timezone

import pytest

from healthmon.checks import CheckResult
from healthmon.config import ServiceConfig
from healthmon.state import Alert, Recovery, ServiceTracker, format_duration

START = datetime(2026, 12, 10, 14, 0, 0, tzinfo=timezone.utc)

WEBSITE = ServiceConfig(
    name="website",
    type="http",
    interval_seconds=30,
    timeout_seconds=5,
    failure_threshold=3,
    url="https://example.com/health",
)

OK = CheckResult(ok=True, response_time_ms=12.0, status_code=200)
FAIL = CheckResult(ok=False, response_time_ms=412.0, status_code=503, error="unexpected status 503")


class FakeClock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeNotifier:
    def __init__(self, failures_before_success=0):
        self.sent = []
        self.failures_left = failures_before_success

    def send(self, notification):
        if self.failures_left > 0:
            self.failures_left -= 1
            raise OSError("smtp server unavailable")
        self.sent.append(notification)


@pytest.fixture
def clock():
    return FakeClock()


def make_tracker(clock, notifier, service=WEBSITE, log_successes=False):
    return ServiceTracker(service, notifier, clock=clock, log_successes=log_successes)


def record_every_30s(tracker, clock, results):
    for result in results:
        tracker.record(result)
        clock.advance(30)


def test_failures_below_threshold_do_not_alert(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL])
    assert tracker.consecutive_failures == 2
    assert tracker.is_down is False
    assert notifier.sent == []


def test_success_resets_failure_count(clock):
    tracker = make_tracker(clock, FakeNotifier())
    record_every_30s(tracker, clock, [FAIL, FAIL, OK])
    assert tracker.consecutive_failures == 0


def test_two_failures_then_success_sends_no_email(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, OK, FAIL, FAIL, OK])
    assert notifier.sent == []


def test_reaching_threshold_sends_one_alert(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL])
    assert tracker.is_down is True
    assert notifier.sent == [
        Alert(
            service=WEBSITE,
            failures=3,
            first_failure_at=START,
            last_error="unexpected status 503",
            last_response_time_ms=412.0,
        )
    ]


def test_staying_down_sends_no_more_alerts(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL] * 10)
    assert len(notifier.sent) == 1
    assert tracker.consecutive_failures == 10


def test_recovery_sends_one_email_with_outage_duration(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL, FAIL, OK, OK, OK])
    assert tracker.is_down is False
    recovery = notifier.sent[1]
    assert recovery == Recovery(service=WEBSITE, down_since=START, recovered_at=START + timedelta(seconds=120))
    assert recovery.duration == timedelta(minutes=2)
    assert len(notifier.sent) == 2


def test_service_failing_at_startup_follows_same_rules(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    tracker.record(FAIL)
    assert notifier.sent == []
    assert tracker.is_down is False


def test_threshold_of_one_alerts_on_first_failure(clock):
    notifier = FakeNotifier()
    service = ServiceConfig(name="db", type="tcp", interval_seconds=30, timeout_seconds=5, failure_threshold=1, host="db", port=5432)
    tracker = make_tracker(clock, notifier, service=service)
    tracker.record(CheckResult(ok=False, response_time_ms=2.0, error="connection refused"))
    assert [type(n) for n in notifier.sent] == [Alert]


def test_failed_alert_is_retried_on_next_check(clock):
    notifier = FakeNotifier(failures_before_success=2)
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL])
    assert notifier.sent == []
    record_every_30s(tracker, clock, [FAIL])
    assert notifier.sent == []
    record_every_30s(tracker, clock, [FAIL, FAIL])
    assert len(notifier.sent) == 1
    assert notifier.sent[0].first_failure_at == START


def test_failed_recovery_is_retried_on_next_check(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL])
    notifier.failures_left = 1
    record_every_30s(tracker, clock, [OK])
    assert len(notifier.sent) == 1
    record_every_30s(tracker, clock, [OK, OK])
    assert len(notifier.sent) == 2
    assert notifier.sent[1].recovered_at == START + timedelta(seconds=90)


def test_unsent_alert_is_replaced_by_recovery(clock):
    notifier = FakeNotifier(failures_before_success=1)
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL, OK])
    assert [type(n) for n in notifier.sent] == [Recovery]


def test_unsent_recovery_is_replaced_by_new_alert(clock):
    notifier = FakeNotifier()
    tracker = make_tracker(clock, notifier)
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL])
    notifier.failures_left = 3
    record_every_30s(tracker, clock, [OK, FAIL, FAIL, FAIL])
    assert [type(n) for n in notifier.sent] == [Alert, Alert]
    assert notifier.sent[1].first_failure_at == START + timedelta(seconds=120)


def test_failure_is_logged_as_warning_in_expected_format(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="healthmon")
    tracker = make_tracker(clock, FakeNotifier())
    tracker.record(FAIL)
    tracker.record(FAIL)
    record = caplog.records[-1]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == 'website http FAIL 2/3 status=503 time=412ms error="unexpected status 503"'


def test_tcp_failure_line_has_no_status(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="healthmon")
    service = ServiceConfig(name="db", type="tcp", interval_seconds=30, timeout_seconds=5, failure_threshold=3, host="db", port=5432)
    tracker = make_tracker(clock, FakeNotifier(), service=service)
    tracker.record(CheckResult(ok=False, response_time_ms=2003.4, error="connection refused"))
    assert caplog.records[-1].getMessage() == 'db tcp FAIL 1/3 time=2003ms error="connection refused"'


def test_state_changes_are_logged_at_error_and_info(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="healthmon")
    tracker = make_tracker(clock, FakeNotifier())
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL, OK])
    messages = [(r.levelno, r.getMessage()) for r in caplog.records]
    assert (logging.ERROR, "website is DOWN after 3 consecutive failures") in messages
    assert (logging.INFO, "website RECOVERED after 1m 30s of downtime") in messages
    assert (logging.INFO, "sent alert email for website") in messages
    assert (logging.INFO, "sent recovery email for website") in messages


def test_failed_send_is_logged_as_error(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="healthmon")
    tracker = make_tracker(clock, FakeNotifier(failures_before_success=1))
    record_every_30s(tracker, clock, [FAIL, FAIL, FAIL])
    record = caplog.records[-1]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "could not send alert email for website: smtp server unavailable (will retry on next check)"


@pytest.mark.parametrize("log_successes, level", [(False, logging.DEBUG), (True, logging.INFO)])
def test_success_log_level_depends_on_setting(clock, caplog, log_successes, level):
    caplog.set_level(logging.DEBUG, logger="healthmon")
    tracker = make_tracker(clock, FakeNotifier(), log_successes=log_successes)
    tracker.record(OK)
    record = caplog.records[-1]
    assert record.levelno == level
    assert record.getMessage() == "website http OK status=200 time=12ms"


@pytest.mark.parametrize(
    "seconds, text",
    [(0, "0s"), (45, "45s"), (90, "1m 30s"), (3600, "1h 0m 0s"), (3725.6, "1h 2m 5s"), (90061, "1d 1h 1m 1s")],
)
def test_format_duration(seconds, text):
    assert format_duration(timedelta(seconds=seconds)) == text
