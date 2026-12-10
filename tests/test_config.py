import textwrap

import pytest

from healthmon.config import PASSWORD_ENV, ConfigError, load_config

VALID_CONFIG = """
[defaults]
interval_seconds = 20
timeout_seconds = 4
failure_threshold = 2

[smtp]
host = "smtp.example.com"
port = 587
security = "starttls"
username = "alerts@example.com"
from = "healthmon@example.com"
to = ["me@example.com", "you@example.com"]

[logging]
file = "monitor.log"
level = "debug"
log_successes = true

[[services]]
name = "website"
type = "http"
url = "https://example.com/health"
expected_status = [200, 204]
interval_seconds = 15

[[services]]
name = "database"
type = "tcp"
host = "10.0.0.5"
port = 5432
failure_threshold = 5
"""

MINIMAL_SERVICE = """
[[services]]
name = "website"
type = "http"
url = "http://localhost/"
"""

SMTP_WITHOUT_LOGIN = """
[smtp]
host = "localhost"
security = "none"
from = "healthmon@example.com"
to = ["me@example.com"]
"""


def write_config(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def problems_for(tmp_path, text, env=None, require_password=True):
    path = write_config(tmp_path, text)
    with pytest.raises(ConfigError) as info:
        load_config(path, env=env or {}, require_password=require_password)
    return info.value.problems


def test_loads_valid_config_with_defaults_and_overrides(tmp_path):
    path = write_config(tmp_path, VALID_CONFIG)
    config = load_config(path, env={PASSWORD_ENV: "secret"})

    website, database = config.services
    assert website.name == "website"
    assert website.type == "http"
    assert website.url == "https://example.com/health"
    assert website.expected_status == (200, 204)
    assert website.interval_seconds == 15
    assert website.timeout_seconds == 4
    assert website.failure_threshold == 2
    assert website.target == "https://example.com/health"

    assert database.type == "tcp"
    assert database.host == "10.0.0.5"
    assert database.port == 5432
    assert database.interval_seconds == 20
    assert database.failure_threshold == 5
    assert database.target == "10.0.0.5:5432"


def test_loads_smtp_and_logging_sections(tmp_path):
    path = write_config(tmp_path, VALID_CONFIG)
    config = load_config(path, env={PASSWORD_ENV: "secret"})

    assert config.smtp.host == "smtp.example.com"
    assert config.smtp.port == 587
    assert config.smtp.security == "starttls"
    assert config.smtp.username == "alerts@example.com"
    assert config.smtp.sender == "healthmon@example.com"
    assert config.smtp.recipients == ("me@example.com", "you@example.com")
    assert config.smtp.password == "secret"
    assert config.smtp.timeout_seconds == 10
    assert config.logging.file == "monitor.log"
    assert config.logging.level == "DEBUG"
    assert config.logging.log_successes is True


def test_password_is_not_shown_in_repr(tmp_path):
    path = write_config(tmp_path, VALID_CONFIG)
    config = load_config(path, env={PASSWORD_ENV: "secret"})
    assert "secret" not in repr(config)


def test_builtin_defaults_apply_without_defaults_section(tmp_path):
    config = load_config(write_config(tmp_path, MINIMAL_SERVICE), env={})
    service = config.services[0]
    assert service.interval_seconds == 30
    assert service.timeout_seconds == 5
    assert service.failure_threshold == 3
    assert service.expected_status == (200,)
    assert config.smtp is None
    assert config.logging.file == "healthmon.log"
    assert config.logging.level == "INFO"
    assert config.logging.log_successes is False


@pytest.mark.parametrize("security, port", [("starttls", 587), ("ssl", 465), ("none", 25)])
def test_smtp_port_defaults_to_match_security(tmp_path, security, port):
    text = SMTP_WITHOUT_LOGIN.replace('"none"', f'"{security}"') + MINIMAL_SERVICE
    config = load_config(write_config(tmp_path, text), env={})
    assert config.smtp.port == port


def test_smtp_without_login_does_not_need_password(tmp_path):
    config = load_config(write_config(tmp_path, SMTP_WITHOUT_LOGIN + MINIMAL_SERVICE), env={})
    assert config.smtp.username is None
    assert config.smtp.password is None


def test_missing_password_is_an_error_when_login_is_configured(tmp_path):
    problems = problems_for(tmp_path, VALID_CONFIG, env={})
    assert problems == [f"smtp: {PASSWORD_ENV} environment variable is not set (needed to log in as alerts@example.com)"]


def test_missing_password_is_allowed_when_not_required(tmp_path):
    config = load_config(write_config(tmp_path, VALID_CONFIG), env={}, require_password=False)
    assert config.smtp.password is None


def test_reports_duplicate_name_bad_port_and_missing_url_together(tmp_path):
    text = """
    [[services]]
    name = "api"
    type = "http"
    url = "http://localhost/"

    [[services]]
    name = "api"
    type = "tcp"
    host = "localhost"
    port = 70000

    [[services]]
    name = "web"
    type = "http"
    """
    problems = problems_for(tmp_path, text)
    assert problems == [
        "service 'api': name is used by more than one service",
        "service 'api': port must be an integer from 1 to 65535 (got 70000)",
        "service 'web': url is required for http services",
    ]


@pytest.mark.parametrize(
    "service_lines, expected",
    [
        ('type = "http"\nurl = "http://x/"', "service #1: name is required and must be a non-empty string"),
        ('name = ""\ntype = "http"\nurl = "http://x/"', "service #1: name is required and must be a non-empty string"),
        ('name = "a"\ntype = "ftp"', "service 'a': type must be 'http' or 'tcp' (got 'ftp')"),
        ('name = "a"\ntype = "http"\nurl = "ftp://x/"', "service 'a': url must start with http:// or https:// (got 'ftp://x/')"),
        ('name = "a"\ntype = "http"\nurl = "http://x/"\nexpected_status = []', "service 'a': expected_status must be a non-empty list of status codes (got [])"),
        ('name = "a"\ntype = "http"\nurl = "http://x/"\nexpected_status = ["200"]', "service 'a': expected_status must be a non-empty list of status codes (got ['200'])"),
        ('name = "a"\ntype = "tcp"\nport = 22', "service 'a': host is required for tcp services"),
        ('name = "a"\ntype = "tcp"\nhost = "x"', "service 'a': port must be an integer from 1 to 65535 (got None)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 0', "service 'a': port must be an integer from 1 to 65535 (got 0)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\ninterval_seconds = 0.5', "service 'a': interval_seconds must be a number >= 1 (got 0.5)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\ntimeout_seconds = 0', "service 'a': timeout_seconds must be a number > 0 (got 0)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\nfailure_threshold = 0', "service 'a': failure_threshold must be an integer >= 1 (got 0)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\nfailure_threshold = 1.5', "service 'a': failure_threshold must be an integer >= 1 (got 1.5)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\nfailure_threshold = true', "service 'a': failure_threshold must be an integer >= 1 (got True)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\ninterval_seconds = 5\ntimeout_seconds = 5', "service 'a': timeout_seconds (5) must be less than interval_seconds (5)"),
        ('name = "a"\ntype = "tcp"\nhost = "x"\nport = 22\nurl = "http://x/"', "service 'a': unknown field 'url'"),
    ],
)
def test_reports_each_service_problem(tmp_path, service_lines, expected):
    problems = problems_for(tmp_path, "[[services]]\n" + service_lines + "\n")
    assert problems == [expected]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", "no services defined: add at least one [[services]] table"),
        ("services = 3", "no services defined: add at least one [[services]] table"),
        ("[alerts]\n" + MINIMAL_SERVICE, "config: unknown section 'alerts'"),
        ("[defaults]\ninterval_seconds = 0\n" + MINIMAL_SERVICE, "defaults: interval_seconds must be a number >= 1 (got 0)"),
        ("[defaults]\nretries = 2\n" + MINIMAL_SERVICE, "defaults: unknown field 'retries'"),
        ("[logging]\nlevel = \"LOUD\"\n" + MINIMAL_SERVICE, "logging: level must be one of DEBUG, INFO, WARNING, ERROR (got 'LOUD')"),
        ("[logging]\nlog_successes = \"yes\"\n" + MINIMAL_SERVICE, "logging: log_successes must be true or false (got 'yes')"),
        ("[logging]\nfile = 3\n" + MINIMAL_SERVICE, "logging: file must be a string (got 3)"),
        (SMTP_WITHOUT_LOGIN.replace('"none"', '"tls"') + MINIMAL_SERVICE, "smtp: security must be one of starttls, ssl, none (got 'tls')"),
        (SMTP_WITHOUT_LOGIN.replace('host = "localhost"', "") + MINIMAL_SERVICE, "smtp: host is required"),
        (SMTP_WITHOUT_LOGIN.replace('from = "healthmon@example.com"', "") + MINIMAL_SERVICE, "smtp: from is required"),
        (SMTP_WITHOUT_LOGIN.replace('to = ["me@example.com"]', "to = []") + MINIMAL_SERVICE, "smtp: to must be a non-empty list of email addresses (got [])"),
        (SMTP_WITHOUT_LOGIN + "port = 0\n" + MINIMAL_SERVICE, "smtp: port must be an integer from 1 to 65535 (got 0)"),
        (SMTP_WITHOUT_LOGIN + "timeout_seconds = -1\n" + MINIMAL_SERVICE, "smtp: timeout_seconds must be a number > 0 (got -1)"),
        (SMTP_WITHOUT_LOGIN + "username = 5\n" + MINIMAL_SERVICE, "smtp: username must be a non-empty string (got 5)"),
    ],
)
def test_reports_each_section_problem(tmp_path, text, expected):
    assert problems_for(tmp_path, text) == [expected]


def test_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError) as info:
        load_config(tmp_path / "missing.toml", env={})
    assert info.value.problems[0].startswith("config file not found:")


def test_reports_invalid_toml(tmp_path):
    problems = problems_for(tmp_path, "[[services]\nname = 1\n")
    assert problems[0].startswith("invalid TOML in ")


def test_config_error_message_lists_every_problem():
    error = ConfigError(["first problem", "second problem"])
    assert str(error) == "first problem\nsecond problem"
