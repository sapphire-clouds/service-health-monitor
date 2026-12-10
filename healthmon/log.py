"""Logging to the console and a rotating file, with secrets masked out."""

from __future__ import annotations

import logging
import logging.handlers
from collections.abc import Iterable

from healthmon.config import LoggingConfig

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUPS = 5


class MaskingFormatter(logging.Formatter):
    """Replaces secret values in the final text, which also covers tracebacks."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__(LOG_FORMAT)
        self.secrets = [secret for secret in secrets if secret]

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text


def setup_logging(config: LoggingConfig, verbose: bool = False, secrets: Iterable[str] = ()) -> logging.Logger:
    """Configure the 'healthmon' logger. Safe to call more than once."""
    logger = logging.getLogger("healthmon")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.DEBUG if verbose else config.level)
    logger.propagate = False

    formatter = MaskingFormatter(secrets)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if config.file:
        handlers.append(
            logging.handlers.RotatingFileHandler(
                config.file, maxBytes=MAX_LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
            )
        )
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger
