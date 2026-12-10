"""Command line interface: parse options and run the chosen command."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from healthmon.config import Config, ConfigError, ServiceConfig, load_config
from healthmon.log import setup_logging
from healthmon.monitor import Monitor, install_signal_handlers, run_check
from healthmon.notifier import ConsoleNotifier, SmtpNotifier

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="healthmon",
        description="Check HTTP and TCP services and send email alerts when they go down or recover.",
    )
    parser.add_argument("--config", default="config.toml", metavar="PATH", help="config file (default: config.toml)")
    command = parser.add_mutually_exclusive_group()
    command.add_argument("--once", action="store_true", help="run every check once, print the results and exit")
    command.add_argument("--check-config", action="store_true", help="validate the config file and exit")
    command.add_argument("--test-email", action="store_true", help="send a test email and exit")
    parser.add_argument("--dry-run", action="store_true", help="print emails to the console instead of sending them")
    parser.add_argument("--verbose", action="store_true", help="log at DEBUG level, including successful checks")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config, require_password=not (args.dry_run or args.once))
    except ConfigError as exc:
        for problem in exc.problems:
            print(f"config error: {problem}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    if args.check_config:
        print(f"config OK: {len(config.services)} service(s)")
        return EXIT_OK
    if args.once:
        return run_once(config.services)
    if args.test_email:
        return send_test_email(config, args.dry_run)
    return run_monitor(config, args.dry_run, args.verbose)


def run_once(services: Sequence[ServiceConfig]) -> int:
    """Check every service in parallel and print one line each, in config order."""
    with ThreadPoolExecutor(max_workers=len(services)) as pool:
        results = list(pool.map(run_check, services))
    name_width = max(len(service.name) for service in services)
    for service, result in zip(services, results):
        status = "UP" if result.ok else "DOWN"
        print(f"{status:<5} {service.name:<{name_width}}  {service.type:<5} {result.summary()}")
    return EXIT_OK if all(result.ok for result in results) else EXIT_FAILED


def send_test_email(config: Config, dry_run: bool) -> int:
    if dry_run:
        ConsoleNotifier().send_test()
        return EXIT_OK
    if config.smtp is None:
        print("error: no [smtp] section in the config, nothing to test", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    try:
        SmtpNotifier(config.smtp).send_test()
    except Exception as exc:
        print(f"could not send test email: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"test email sent to {', '.join(config.smtp.recipients)}")
    return EXIT_OK


def run_monitor(config: Config, dry_run: bool, verbose: bool) -> int:
    secrets = [config.smtp.password] if config.smtp and config.smtp.password else []
    try:
        logger = setup_logging(config.logging, verbose=verbose, secrets=secrets)
    except OSError as exc:
        print(f"error: could not open log file {config.logging.file}: {exc.strerror}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    if dry_run or config.smtp is None:
        if not dry_run:
            logger.warning("no [smtp] section in config: emails will be printed to the console instead of sent")
        notifier = ConsoleNotifier()
    else:
        notifier = SmtpNotifier(config.smtp)

    monitor = Monitor(config.services, notifier, log_successes=config.logging.log_successes)
    install_signal_handlers(monitor.stop)
    monitor.run()
    return EXIT_OK
