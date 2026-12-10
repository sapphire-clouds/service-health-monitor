import io
import smtplib
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

from healthmon import notifier
from healthmon.config import ServiceConfig, SmtpConfig
from healthmon.notifier import ConsoleNotifier, SmtpNotifier, build_message, build_test_message
from healthmon.state import Alert, Recovery

DOWN_AT = datetime(2026, 12, 10, 14, 0, 0, tzinfo=timezone.utc)

WEBSITE = ServiceConfig(
    name="website",
    type="http",
    interval_seconds=30,
    timeout_seconds=5,
    failure_threshold=3,
    url="https://example.com/health",
)
ALERT = Alert(
    service=WEBSITE,
    failures=3,
    first_failure_at=DOWN_AT,
    last_error="unexpected status 503",
    last_response_time_ms=412.4,
)
RECOVERY = Recovery(service=WEBSITE, down_since=DOWN_AT, recovered_at=DOWN_AT + timedelta(minutes=12, seconds=5))


def make_smtp(security="starttls", username="alerts@example.com", password="secret"):
    return SmtpConfig(
        host="smtp.example.com",
        port=587,
        security=security,
        sender="healthmon@example.com",
        recipients=("me@example.com", "you@example.com"),
        username=username,
        password=password,
        timeout_seconds=7,
    )


def test_alert_message_has_expected_subject_and_body():
    subject, body = build_message(ALERT)
    assert subject == "[DOWN] website is not responding"
    assert "Service: website" in body
    assert "Target: https://example.com/health" in body
    assert "Failures: 3 consecutive checks" in body
    assert "First failure: 2026-12-10 14:00:00 +0000" in body
    assert "Last error: unexpected status 503" in body
    assert "Last response time: 412 ms" in body


def test_alert_without_response_time_says_not_available():
    alert = Alert(WEBSITE, failures=3, first_failure_at=DOWN_AT, last_error="timed out", last_response_time_ms=None)
    _, body = build_message(alert)
    assert "Last response time: n/a" in body


def test_recovery_message_has_expected_subject_and_body():
    subject, body = build_message(RECOVERY)
    assert subject == "[RECOVERED] website is back up"
    assert "Service: website" in body
    assert "Target: https://example.com/health" in body
    assert "Down since: 2026-12-10 14:00:00 +0000" in body
    assert "Recovered at: 2026-12-10 14:12:05 +0000" in body
    assert "Outage duration: 12m 5s" in body


def test_test_message_has_subject_and_body():
    subject, body = build_test_message()
    assert subject == "[TEST] healthmon test email"
    assert "SMTP settings work" in body


@pytest.fixture
def smtp_mocks(monkeypatch):
    plain = mock.MagicMock(name="SMTP")
    secure = mock.MagicMock(name="SMTP_SSL")
    monkeypatch.setattr(notifier.smtplib, "SMTP", plain)
    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", secure)
    return plain, secure


def sent_message(smtp_class):
    client = smtp_class.return_value.__enter__.return_value
    [call] = client.send_message.call_args_list
    return call.args[0]


def test_starttls_connects_upgrades_logs_in_and_sends(smtp_mocks):
    plain, secure = smtp_mocks
    SmtpNotifier(make_smtp("starttls")).send(ALERT)

    plain.assert_called_once_with("smtp.example.com", 587, timeout=7)
    client = plain.return_value.__enter__.return_value
    client.starttls.assert_called_once()
    client.login.assert_called_once_with("alerts@example.com", "secret")
    secure.assert_not_called()

    message = sent_message(plain)
    assert message["Subject"] == "[DOWN] website is not responding"
    assert message["From"] == "healthmon@example.com"
    assert message["To"] == "me@example.com, you@example.com"
    assert message["Date"]
    assert "Last error: unexpected status 503" in message.get_content()


def test_ssl_uses_implicit_tls_connection(smtp_mocks):
    plain, secure = smtp_mocks
    SmtpNotifier(make_smtp("ssl")).send(RECOVERY)

    plain.assert_not_called()
    assert secure.call_args.args == ("smtp.example.com", 587)
    assert secure.call_args.kwargs["timeout"] == 7
    assert secure.call_args.kwargs["context"] is not None
    client = secure.return_value.__enter__.return_value
    client.starttls.assert_not_called()
    client.login.assert_called_once_with("alerts@example.com", "secret")
    assert sent_message(secure)["Subject"] == "[RECOVERED] website is back up"


def test_no_security_without_username_skips_tls_and_login(smtp_mocks):
    plain, _ = smtp_mocks
    SmtpNotifier(make_smtp("none", username=None, password=None)).send(ALERT)

    client = plain.return_value.__enter__.return_value
    client.starttls.assert_not_called()
    client.login.assert_not_called()
    client.send_message.assert_called_once()


def test_send_errors_are_raised_so_the_caller_can_retry(smtp_mocks):
    plain, _ = smtp_mocks
    client = plain.return_value.__enter__.return_value
    client.login.side_effect = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    with pytest.raises(smtplib.SMTPAuthenticationError):
        SmtpNotifier(make_smtp()).send(ALERT)
    client.send_message.assert_not_called()


def test_send_test_message_uses_same_connection_settings(smtp_mocks):
    plain, _ = smtp_mocks
    SmtpNotifier(make_smtp()).send_test()
    assert sent_message(plain)["Subject"] == "[TEST] healthmon test email"


def test_console_notifier_prints_email_instead_of_sending():
    stream = io.StringIO()
    console = ConsoleNotifier(stream=stream)
    console.send(ALERT)
    output = stream.getvalue()
    assert "Subject: [DOWN] website is not responding" in output
    assert "Last error: unexpected status 503" in output
    assert "dry run" in output


def test_console_notifier_prints_test_message():
    stream = io.StringIO()
    ConsoleNotifier(stream=stream).send_test()
    assert "Subject: [TEST] healthmon test email" in stream.getvalue()
