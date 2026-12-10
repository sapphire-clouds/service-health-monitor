import logging
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

from healthmon import cli, notifier
from healthmon.config import PASSWORD_ENV

SMTP_SECTION = """
[smtp]
host = "smtp.example.com"
port = 587
security = "starttls"
username = "alerts@example.com"
from = "healthmon@example.com"
to = ["me@example.com"]
"""


@pytest.fixture(autouse=True)
def no_password(monkeypatch):
    monkeypatch.delenv(PASSWORD_ENV, raising=False)


def write_config(tmp_path, services, smtp=""):
    log_file = (tmp_path / "healthmon.log").as_posix()
    path = tmp_path / "config.toml"
    path.write_text(f'{smtp}\n[logging]\nfile = "{log_file}"\n\n{services}', encoding="utf-8")
    return str(path)


def http_service(name, url, interval=30, threshold=3):
    return f"""
[[services]]
name = "{name}"
type = "http"
url = "{url}"
interval_seconds = {interval}
timeout_seconds = 0.5
failure_threshold = {threshold}
"""


def tcp_service(name, port, interval=30, threshold=3, timeout=0.5):
    return f"""
[[services]]
name = "{name}"
type = "tcp"
host = "127.0.0.1"
port = {port}
interval_seconds = {interval}
timeout_seconds = {timeout}
failure_threshold = {threshold}
"""


def test_check_config_accepts_valid_file(tmp_path, capsys):
    path = write_config(tmp_path, http_service("web", "http://localhost/"))
    assert cli.main(["--config", path, "--check-config"]) == 0
    assert capsys.readouterr().out.strip() == "config OK: 1 service(s)"


def test_check_config_reports_all_problems_with_exit_code_2(tmp_path, capsys):
    services = (
        http_service("api", "http://localhost/")
        + tcp_service("api", 70000)
        + '\n[[services]]\nname = "web"\ntype = "http"\n'
    )
    path = write_config(tmp_path, services)
    assert cli.main(["--config", path, "--check-config"]) == 2
    err = capsys.readouterr().err
    assert "config error: service 'api': name is used by more than one service" in err
    assert "config error: service 'api': port must be an integer from 1 to 65535 (got 70000)" in err
    assert "config error: service 'web': url is required for http services" in err


def test_missing_config_file_exits_with_2(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "nope.toml"), "--check-config"]) == 2
    assert "config file not found" in capsys.readouterr().err


def test_missing_password_fails_unless_dry_run(tmp_path, capsys):
    path = write_config(tmp_path, http_service("web", "http://localhost/"), smtp=SMTP_SECTION)
    assert cli.main(["--config", path, "--check-config"]) == 2
    assert PASSWORD_ENV in capsys.readouterr().err
    assert cli.main(["--config", path, "--check-config", "--dry-run"]) == 0


def test_once_exits_0_when_all_services_are_up(tmp_path, capsys, http_server, tcp_listener):
    path = write_config(tmp_path, http_service("web", f"{http_server}/ok") + tcp_service("db", tcp_listener))
    assert cli.main(["--config", path, "--once"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("UP    web  http  status=200 time=")
    assert lines[1].startswith("UP    db   tcp   time=")


def test_once_exits_1_when_any_service_fails(tmp_path, capsys, http_server, closed_port):
    # Windows retries a refused connection for about two seconds before reporting it.
    services = http_service("web", f"{http_server}/error") + tcp_service("db", closed_port, timeout=5)
    path = write_config(tmp_path, services)
    assert cli.main(["--config", path, "--once"]) == 1
    out = capsys.readouterr().out
    assert 'DOWN  web  http  status=500' in out
    assert 'error="unexpected status 500"' in out
    assert 'DOWN  db   tcp' in out
    assert 'error="connection refused"' in out


def test_test_email_dry_run_prints_message(tmp_path, capsys):
    path = write_config(tmp_path, http_service("web", "http://localhost/"), smtp=SMTP_SECTION)
    assert cli.main(["--config", path, "--test-email", "--dry-run"]) == 0
    assert "Subject: [TEST] healthmon test email" in capsys.readouterr().out


def test_test_email_sends_over_smtp(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(PASSWORD_ENV, "secret")
    smtp_class = mock.MagicMock()
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp_class)
    path = write_config(tmp_path, http_service("web", "http://localhost/"), smtp=SMTP_SECTION)

    assert cli.main(["--config", path, "--test-email"]) == 0
    client = smtp_class.return_value.__enter__.return_value
    client.login.assert_called_once_with("alerts@example.com", "secret")
    client.send_message.assert_called_once()
    assert "test email sent to me@example.com" in capsys.readouterr().out


def test_test_email_failure_exits_with_1(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(PASSWORD_ENV, "secret")
    smtp_class = mock.MagicMock(side_effect=OSError("connection refused"))
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp_class)
    path = write_config(tmp_path, http_service("web", "http://localhost/"), smtp=SMTP_SECTION)

    assert cli.main(["--config", path, "--test-email"]) == 1
    assert "could not send test email: connection refused" in capsys.readouterr().err


def test_test_email_needs_smtp_section(tmp_path, capsys):
    path = write_config(tmp_path, http_service("web", "http://localhost/"))
    assert cli.main(["--config", path, "--test-email"]) == 2
    assert "no [smtp] section" in capsys.readouterr().err


def test_options_that_pick_a_command_cannot_be_combined(tmp_path):
    with pytest.raises(SystemExit) as info:
        cli.main(["--config", "x.toml", "--once", "--check-config"])
    assert info.value.code == 2


def test_unwritable_log_file_exits_with_2(tmp_path, capsys):
    path = tmp_path / "config.toml"
    bad_log = (tmp_path / "missing-dir" / "healthmon.log").as_posix()
    path.write_text(f'[logging]\nfile = "{bad_log}"\n' + http_service("web", "http://localhost/"), encoding="utf-8")
    assert cli.main(["--config", str(path), "--dry-run"]) == 2
    assert "could not open log file" in capsys.readouterr().err


def run_main_in_thread(argv, monkeypatch):
    """Run cli.main in a thread, capturing the stop function it would give to the signal handlers."""
    stop_holder = []
    monkeypatch.setattr(cli, "install_signal_handlers", stop_holder.append)
    outcome = {}
    thread = threading.Thread(target=lambda: outcome.setdefault("code", cli.main(argv)))
    thread.start()
    return thread, stop_holder, outcome


def wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_dry_run_prints_alert_email_and_stops_cleanly(tmp_path, capsys, monkeypatch, closed_port):
    path = write_config(tmp_path, tcp_service("db", closed_port, interval=1, threshold=1))
    thread, stop_holder, outcome = run_main_in_thread(["--config", path, "--dry-run", "--verbose"], monkeypatch)
    try:
        assert wait_for(lambda: "[DOWN] db is not responding" in capsys.readouterr().out)
        assert logging.getLogger("healthmon").level == logging.DEBUG
    finally:
        wait_for(lambda: stop_holder)
        stop_holder[0]()
        thread.join(timeout=10)
    assert outcome["code"] == 0
    log_text = (tmp_path / "healthmon.log").read_text(encoding="utf-8")
    assert "db is DOWN after 1 consecutive failures" in log_text
    assert "healthmon stopped" in log_text


def test_without_smtp_section_emails_go_to_console_with_warning(tmp_path, monkeypatch):
    path = write_config(tmp_path, http_service("web", "http://localhost/", interval=5))
    thread, stop_holder, outcome = run_main_in_thread(["--config", path], monkeypatch)
    assert wait_for(lambda: stop_holder)
    stop_holder[0]()
    thread.join(timeout=10)
    assert outcome["code"] == 0
    log_text = (tmp_path / "healthmon.log").read_text(encoding="utf-8")
    assert "no [smtp] section in config" in log_text


def test_runs_as_python_module(tmp_path):
    path = write_config(tmp_path, http_service("web", "http://localhost/"))
    completed = subprocess.run(
        [sys.executable, "-m", "healthmon", "--config", path, "--check-config"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0
    assert "config OK" in completed.stdout


def test_once_does_not_need_smtp_password(tmp_path, capsys, tcp_listener):
    path = write_config(tmp_path, tcp_service("db", tcp_listener), smtp=SMTP_SECTION)
    assert cli.main(["--config", path, "--once"]) == 0
    assert capsys.readouterr().out.startswith("UP    db")
