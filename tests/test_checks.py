from healthmon import checks
from healthmon.checks import CheckResult, tcp_check


def test_check_result_defaults_to_no_status_and_no_error():
    result = CheckResult(ok=True, response_time_ms=12.5)
    assert result.ok is True
    assert result.response_time_ms == 12.5
    assert result.status_code is None
    assert result.error is None


def test_check_result_holds_failure_details():
    result = CheckResult(ok=False, response_time_ms=400.0, status_code=503, error="unexpected status 503")
    assert result.ok is False
    assert result.status_code == 503
    assert result.error == "unexpected status 503"


def test_tcp_check_succeeds_against_listener(tcp_listener):
    result = tcp_check("127.0.0.1", tcp_listener, timeout=2)
    assert result.ok is True
    assert result.error is None
    assert result.status_code is None
    assert result.response_time_ms >= 0


def test_tcp_check_reports_connection_refused(closed_port):
    result = tcp_check("127.0.0.1", closed_port, timeout=5)
    assert result.ok is False
    assert result.error == "connection refused"
    assert result.response_time_ms is not None


def test_tcp_check_reports_dns_failure():
    result = tcp_check("no-such-host.invalid", 80, timeout=5)
    assert result.ok is False
    assert result.error.startswith("dns lookup failed")


def test_tcp_check_reports_timeout(monkeypatch):
    def hang(address, timeout):
        raise TimeoutError("timed out")

    monkeypatch.setattr(checks.socket, "create_connection", hang)
    result = tcp_check("10.0.0.5", 5432, timeout=2)
    assert result.ok is False
    assert result.error == "timed out after 2s"


def test_tcp_check_turns_unexpected_exceptions_into_failures(monkeypatch):
    def broken(address, timeout):
        raise ValueError("something odd")

    monkeypatch.setattr(checks.socket, "create_connection", broken)
    result = tcp_check("127.0.0.1", 1, timeout=1)
    assert result.ok is False
    assert result.error == "ValueError: something odd"
