"""Load the TOML config, apply defaults and report every problem at once."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PASSWORD_ENV = "HEALTHMON_SMTP_PASSWORD"
SMTP_DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ServiceConfig:
    name: str
    type: str
    interval_seconds: float
    timeout_seconds: float
    failure_threshold: int
    url: str | None = None
    expected_status: tuple[int, ...] = (200,)
    host: str | None = None
    port: int | None = None

    @property
    def target(self) -> str:
        return self.url if self.type == "http" else f"{self.host}:{self.port}"


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str
    sender: str
    recipients: tuple[str, ...]
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    timeout_seconds: float = 10


@dataclass(frozen=True)
class LoggingConfig:
    file: str = "healthmon.log"
    level: str = "INFO"
    log_successes: bool = False


@dataclass(frozen=True)
class Config:
    services: list[ServiceConfig]
    smtp: SmtpConfig | None
    logging: LoggingConfig


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_port(value: Any) -> bool:
    return _is_int(value) and 1 <= value <= 65535


TIMING_RULES: dict[str, tuple[Callable[[Any], bool], str]] = {
    "interval_seconds": (lambda v: _is_number(v) and v >= 1, "must be a number >= 1"),
    "timeout_seconds": (lambda v: _is_number(v) and v > 0, "must be a number > 0"),
    "failure_threshold": (lambda v: _is_int(v) and v >= 1, "must be an integer >= 1"),
}
BUILTIN_TIMING = {"interval_seconds": 30, "timeout_seconds": 5, "failure_threshold": 3}
SERVICE_KEYS = {"name", "type", *TIMING_RULES}
TYPE_KEYS = {"http": {"url", "expected_status"}, "tcp": {"host", "port"}}
SMTP_KEYS = {"host", "port", "security", "username", "from", "to", "timeout_seconds"}
LOGGING_KEYS = {"file", "level", "log_successes"}
SECTIONS = {"defaults", "smtp", "logging", "services"}


def load_config(
    path: str | Path, env: Mapping[str, str] | None = None, require_password: bool = True
) -> Config:
    """Read and validate a config file. Raises ConfigError listing every problem found."""
    path = Path(path)
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise ConfigError([f"config file not found: {path}"]) from None
    except OSError as exc:
        raise ConfigError([f"could not read config file {path}: {exc.strerror}"]) from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError([f"invalid TOML in {path}: {exc}"]) from None
    return parse_config(data, os.environ if env is None else env, require_password)


def parse_config(data: dict[str, Any], env: Mapping[str, str], require_password: bool = True) -> Config:
    problems: list[str] = []
    for key in sorted(set(data) - SECTIONS):
        problems.append(f"config: unknown section '{key}'")
    defaults_table = _table(data, "defaults", problems)
    _check_unknown_keys(defaults_table, set(TIMING_RULES), "defaults", problems)
    defaults = _parse_timing(defaults_table, "defaults", BUILTIN_TIMING, problems)
    services = _parse_services(data.get("services"), defaults, problems)
    smtp = _parse_smtp(_table(data, "smtp", problems), env, require_password, problems) if "smtp" in data else None
    logging_config = _parse_logging(_table(data, "logging", problems), problems)
    if problems:
        raise ConfigError(problems)
    return Config(services=services, smtp=smtp, logging=logging_config)


def _table(data: dict[str, Any], key: str, problems: list[str]) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        problems.append(f"config: [{key}] must be a table")
        return {}
    return value


def _check_unknown_keys(table: dict[str, Any], allowed: set[str], label: str, problems: list[str]) -> None:
    for key in sorted(set(table) - allowed):
        problems.append(f"{label}: unknown field '{key}'")


def _parse_timing(
    table: dict[str, Any], label: str, fallback: dict[str, Any], problems: list[str]
) -> dict[str, Any]:
    values = dict(fallback)
    for key, (is_valid, rule) in TIMING_RULES.items():
        if key not in table:
            continue
        if is_valid(table[key]):
            values[key] = table[key]
        else:
            problems.append(f"{label}: {key} {rule} (got {table[key]!r})")
    return values


def _parse_services(raw: Any, defaults: dict[str, Any], problems: list[str]) -> list[ServiceConfig]:
    if not isinstance(raw, list) or not raw:
        problems.append("no services defined: add at least one [[services]] table")
        return []
    services = []
    seen_names: set[str] = set()
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            problems.append(f"service #{index}: must be a table")
            continue
        name = entry.get("name")
        if _is_text(name):
            label = f"service '{name}'"
            if name in seen_names:
                problems.append(f"{label}: name is used by more than one service")
            seen_names.add(name)
        else:
            label = f"service #{index}"
            problems.append(f"{label}: name is required and must be a non-empty string")
        service = _parse_service(entry, label, defaults, problems)
        if service is not None:
            services.append(service)
    return services


def _parse_service(
    entry: dict[str, Any], label: str, defaults: dict[str, Any], problems: list[str]
) -> ServiceConfig | None:
    kind = entry.get("type")
    if kind not in TYPE_KEYS:
        problems.append(f"{label}: type must be 'http' or 'tcp' (got {kind!r})")
        return None
    _check_unknown_keys(entry, SERVICE_KEYS | TYPE_KEYS[kind], label, problems)
    problems_before = len(problems)
    timing = _parse_timing(entry, label, defaults, problems)
    # Only compare the two values when both are valid, to avoid a misleading second error.
    if len(problems) == problems_before and timing["timeout_seconds"] >= timing["interval_seconds"]:
        problems.append(
            f"{label}: timeout_seconds ({timing['timeout_seconds']}) must be less than "
            f"interval_seconds ({timing['interval_seconds']})"
        )
    target = _parse_http_target(entry, label, problems) if kind == "http" else _parse_tcp_target(entry, label, problems)
    return ServiceConfig(name=entry.get("name", ""), type=kind, **timing, **target)


def _parse_http_target(entry: dict[str, Any], label: str, problems: list[str]) -> dict[str, Any]:
    url = entry.get("url")
    if url is None:
        problems.append(f"{label}: url is required for http services")
    elif not isinstance(url, str) or not url.startswith(("http://", "https://")):
        problems.append(f"{label}: url must start with http:// or https:// (got {url!r})")
    expected = entry.get("expected_status", [200])
    if not isinstance(expected, list) or not expected or not all(_is_int(code) for code in expected):
        problems.append(f"{label}: expected_status must be a non-empty list of status codes (got {expected!r})")
        expected = [200]
    return {"url": url, "expected_status": tuple(expected)}


def _parse_tcp_target(entry: dict[str, Any], label: str, problems: list[str]) -> dict[str, Any]:
    host = entry.get("host")
    if not _is_text(host):
        problems.append(f"{label}: host is required for tcp services")
    port = entry.get("port")
    if not _is_port(port):
        problems.append(f"{label}: port must be an integer from 1 to 65535 (got {port!r})")
    return {"host": host, "port": port}


def _parse_smtp(
    table: dict[str, Any], env: Mapping[str, str], require_password: bool, problems: list[str]
) -> SmtpConfig:
    label = "smtp"
    _check_unknown_keys(table, SMTP_KEYS, label, problems)
    for key in ("host", "from"):
        if not _is_text(table.get(key)):
            problems.append(f"{label}: {key} is required")
    security = table.get("security", "starttls")
    if security not in SMTP_DEFAULT_PORTS:
        problems.append(f"{label}: security must be one of starttls, ssl, none (got {security!r})")
        security = "starttls"
    port = table.get("port", SMTP_DEFAULT_PORTS[security])
    if not _is_port(port):
        problems.append(f"{label}: port must be an integer from 1 to 65535 (got {port!r})")
    recipients = table.get("to")
    if not isinstance(recipients, list) or not recipients or not all(_is_text(r) for r in recipients):
        problems.append(f"{label}: to must be a non-empty list of email addresses (got {recipients!r})")
        recipients = []
    timeout = table.get("timeout_seconds", 10)
    if not (_is_number(timeout) and timeout > 0):
        problems.append(f"{label}: timeout_seconds must be a number > 0 (got {timeout!r})")
    username = table.get("username")
    if username is not None and not _is_text(username):
        problems.append(f"{label}: username must be a non-empty string (got {username!r})")
    password = env.get(PASSWORD_ENV) or None
    if _is_text(username) and password is None and require_password:
        problems.append(f"{label}: {PASSWORD_ENV} environment variable is not set (needed to log in as {username})")
    return SmtpConfig(
        host=table.get("host", ""),
        port=port,
        security=security,
        sender=table.get("from", ""),
        recipients=tuple(recipients),
        username=username,
        password=password,
        timeout_seconds=timeout,
    )


def _parse_logging(table: dict[str, Any], problems: list[str]) -> LoggingConfig:
    label = "logging"
    _check_unknown_keys(table, LOGGING_KEYS, label, problems)
    file = table.get("file", LoggingConfig.file)
    if not isinstance(file, str):
        problems.append(f"{label}: file must be a string (got {file!r})")
    level = table.get("level", LoggingConfig.level)
    if not isinstance(level, str) or level.upper() not in LOG_LEVELS:
        problems.append(f"{label}: level must be one of {', '.join(LOG_LEVELS)} (got {level!r})")
        level = LoggingConfig.level
    log_successes = table.get("log_successes", False)
    if not isinstance(log_successes, bool):
        problems.append(f"{label}: log_successes must be true or false (got {log_successes!r})")
    return LoggingConfig(file=file, level=level.upper(), log_successes=log_successes is True)
