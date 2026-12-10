from healthmon.checks import CheckResult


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
