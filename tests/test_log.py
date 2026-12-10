import logging
import logging.handlers
import re

from healthmon.config import LoggingConfig
from healthmon.log import setup_logging

LINE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} WARNING website http FAIL 2/3 time=412ms$")


def test_logs_to_console_and_file_in_expected_format(tmp_path, capsys):
    log_file = tmp_path / "healthmon.log"
    logger = setup_logging(LoggingConfig(file=str(log_file)))
    logger.warning("website http FAIL 2/3 time=412ms")

    console_line = capsys.readouterr().err.strip()
    file_line = log_file.read_text(encoding="utf-8").strip()
    assert LINE_PATTERN.match(console_line)
    assert LINE_PATTERN.match(file_line)


def test_file_handler_rotates_at_one_megabyte_with_five_backups(tmp_path):
    logger = setup_logging(LoggingConfig(file=str(tmp_path / "healthmon.log")))
    [file_handler] = [h for h in logger.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert file_handler.maxBytes == 1_000_000
    assert file_handler.backupCount == 5


def test_empty_file_setting_logs_to_console_only():
    logger = setup_logging(LoggingConfig(file=""))
    assert len(logger.handlers) == 1
    assert not isinstance(logger.handlers[0], logging.FileHandler)


def test_level_comes_from_config_and_verbose_overrides_it(tmp_path, capsys):
    logger = setup_logging(LoggingConfig(file="", level="WARNING"))
    logger.info("hidden")
    assert capsys.readouterr().err == ""

    logger = setup_logging(LoggingConfig(file="", level="WARNING"), verbose=True)
    logger.debug("shown")
    assert "DEBUG shown" in capsys.readouterr().err


def test_setting_up_twice_does_not_duplicate_lines(capsys):
    setup_logging(LoggingConfig(file=""))
    logger = setup_logging(LoggingConfig(file=""))
    logger.warning("once")
    assert capsys.readouterr().err.count("once") == 1


def test_secrets_are_masked_in_messages_and_tracebacks(tmp_path, capsys):
    log_file = tmp_path / "healthmon.log"
    logger = setup_logging(LoggingConfig(file=str(log_file)), secrets=["hunter2"])
    logger.error("login failed with password %s", "hunter2")
    try:
        raise RuntimeError("bad password hunter2")
    except RuntimeError:
        logger.exception("send failed")

    console = capsys.readouterr().err
    file_text = log_file.read_text(encoding="utf-8")
    for text in (console, file_text):
        assert "hunter2" not in text
        assert "login failed with password ***" in text
        assert "bad password ***" in text
