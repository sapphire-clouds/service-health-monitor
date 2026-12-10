"""Build alert and recovery emails and send them over SMTP (or print them in dry-run mode)."""

from __future__ import annotations

import smtplib
import socket
import ssl
import sys
import threading
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate
from typing import TextIO

from healthmon.config import SmtpConfig
from healthmon.state import Alert, Notification, format_duration

TIME_FORMAT = "%Y-%m-%d %H:%M:%S %z"


def _format_time(moment: datetime) -> str:
    return moment.strftime(TIME_FORMAT)


def build_message(notification: Notification) -> tuple[str, str]:
    """Return the (subject, body) of the email for an alert or recovery."""
    service = notification.service
    if isinstance(notification, Alert):
        response_time = notification.last_response_time_ms
        subject = f"[DOWN] {service.name} is not responding"
        lines = [
            f"Service: {service.name}",
            f"Target: {service.target}",
            f"Failures: {notification.failures} consecutive checks",
            f"First failure: {_format_time(notification.first_failure_at)}",
            f"Last error: {notification.last_error}",
            f"Last response time: {'n/a' if response_time is None else f'{response_time:.0f} ms'}",
            "",
            "You will get another email when the service recovers.",
        ]
    else:
        subject = f"[RECOVERED] {service.name} is back up"
        lines = [
            f"Service: {service.name}",
            f"Target: {service.target}",
            f"Down since: {_format_time(notification.down_since)}",
            f"Recovered at: {_format_time(notification.recovered_at)}",
            f"Outage duration: {format_duration(notification.duration)}",
        ]
    return subject, "\n".join(lines) + "\n"


def build_test_message() -> tuple[str, str]:
    body = (
        f"This is a test message from healthmon on {socket.gethostname()}.\n"
        "If you can read it, the SMTP settings work.\n"
    )
    return "[TEST] healthmon test email", body


class SmtpNotifier:
    """Sends each email over a new SMTP connection. Errors are raised so the caller can retry."""

    def __init__(self, smtp: SmtpConfig) -> None:
        self.smtp = smtp

    def send(self, notification: Notification) -> None:
        self._send_email(*build_message(notification))

    def send_test(self) -> None:
        self._send_email(*build_test_message())

    def _send_email(self, subject: str, body: str) -> None:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.smtp.sender
        message["To"] = ", ".join(self.smtp.recipients)
        message["Date"] = formatdate(localtime=True)
        message.set_content(body)
        with self._connect() as client:
            if self.smtp.security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if self.smtp.username:
                client.login(self.smtp.username, self.smtp.password)
            client.send_message(message)

    def _connect(self) -> smtplib.SMTP:
        smtp = self.smtp
        if smtp.security == "ssl":
            return smtplib.SMTP_SSL(
                smtp.host, smtp.port, timeout=smtp.timeout_seconds, context=ssl.create_default_context()
            )
        return smtplib.SMTP(smtp.host, smtp.port, timeout=smtp.timeout_seconds)


class ConsoleNotifier:
    """Prints emails instead of sending them (used for --dry-run)."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream
        # Workers share one notifier; keep each printed email in one piece.
        self._lock = threading.Lock()

    def send(self, notification: Notification) -> None:
        self._print_email(*build_message(notification))

    def send_test(self) -> None:
        self._print_email(*build_test_message())

    def _print_email(self, subject: str, body: str) -> None:
        stream = self.stream or sys.stdout
        with self._lock:
            stream.write(f"----- email (dry run, not sent) -----\nSubject: {subject}\n\n{body}--------------------------------------\n")
            stream.flush()
