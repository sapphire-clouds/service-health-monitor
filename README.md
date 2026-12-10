# Service Health Monitor

healthmon is a small command-line program that checks HTTP and TCP services at regular intervals and logs every failure with its response time. When a service stays down for several checks in a row it sends an email alert, and when the service comes back it sends a recovery email with the length of the outage.

## Features

- HTTP checks (GET, expected status codes, TLS certificate verification) and TCP port checks
- Clear failure reasons: timeout, connection refused, DNS failure, TLS error, unexpected status code
- One thread per service with its own interval, so a slow service does not delay the others
- One alert after a set number of consecutive failures, one recovery email with the outage duration
- Emails that fail to send are retried on the next check
- Console and rotating file logging (1 MB, 5 backups); standard library only at runtime

## Requirements

- Python 3.11 or newer, on Linux to run it as a service (Windows and macOS work for development)
- An SMTP server for sending emails (not needed with `--dry-run`)

## Installation

```bash
git clone https://github.com/sapphire-clouds/service-health-monitor.git
cd service-health-monitor
python3 -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate
pip install -e ".[dev]"          # or "pip install ." without the test tools
cp config.example.toml config.toml
```

## Configuration

`config.toml` is ignored by git, so real settings stay local. The file has four parts:

- `[defaults]`: `interval_seconds` (default 30, at least 1), `timeout_seconds` (default 5, less than the interval) and `failure_threshold` (default 3).
- `[smtp]`: `host`, `port`, `security` (`starttls`, `ssl` or `none`), an optional `username` for login, `from`, a list of `to` addresses and `timeout_seconds` (default 10). Without this section, emails are printed to the console.
- `[logging]`: the log `file` (`""` for console only), the `level` and `log_successes` (log successful checks at INFO instead of DEBUG).
- `[[services]]`: one table per service with a unique `name` and a `type`. HTTP services need a `url` and may set `expected_status` (default `[200]`); TCP services need a `host` and `port`. Any `[defaults]` value can be overridden per service.

The SMTP password is never stored in the config. It is read from an environment variable, which is required when `username` is set:

```bash
export HEALTHMON_SMTP_PASSWORD='your-app-password'
```

If the config has problems, healthmon lists every one of them with the service and field, and exits with code 2.

## Usage

```bash
python -m healthmon --config config.toml                 # run until stopped with Ctrl+C
python -m healthmon --config config.toml --check-config  # validate the config and exit
python -m healthmon --config config.toml --once          # check each service once and exit
python -m healthmon --config config.toml --test-email    # send a test email and exit
python -m healthmon --config config.toml --dry-run       # print emails instead of sending them
python -m healthmon --config config.toml --verbose       # log at DEBUG level
```

`--config` defaults to `config.toml`. `--once` exits with 0 if every service is up and 1 if any failed; `--test-email` exits with 1 if sending fails. `--dry-run` does not need the SMTP password and can be combined with the other options. The `healthmon` command installed by pip is the same as `python -m healthmon`.

## Example output

A dry run where the web server was stopped and started again about half a minute later:

```
2026-12-10 21:54:26,251 INFO local-web http OK status=200 time=3ms
2026-12-10 21:54:33,294 WARNING local-web http FAIL 1/3 time=2045ms error="connection refused"
2026-12-10 21:54:38,290 WARNING local-web http FAIL 2/3 time=2034ms error="connection refused"
2026-12-10 21:54:43,283 WARNING local-web http FAIL 3/3 time=2023ms error="connection refused"
2026-12-10 21:54:43,283 ERROR local-web is DOWN after 3 consecutive failures
----- email (dry run, not sent) -----
Subject: [DOWN] local-web is not responding

Service: local-web
Target: http://127.0.0.1:8765/
Failures: 3 consecutive checks
First failure: 2026-12-10 21:54:33 +0530
Last error: connection refused
Last response time: 2023 ms

You will get another email when the service recovers.
--------------------------------------
2026-12-10 21:54:43,285 INFO sent alert email for local-web
2026-12-10 21:54:48,300 WARNING local-web http FAIL 4/3 time=2032ms error="connection refused"
2026-12-10 21:54:53,309 WARNING local-web http FAIL 5/3 time=2032ms error="connection refused"
2026-12-10 21:54:58,319 WARNING local-web http FAIL 6/3 time=2029ms error="connection refused"
2026-12-10 21:55:01,302 INFO local-web http OK status=200 time=5ms
2026-12-10 21:55:01,303 INFO local-web RECOVERED after 28s of downtime
----- email (dry run, not sent) -----
Subject: [RECOVERED] local-web is back up

Service: local-web
Target: http://127.0.0.1:8765/
Down since: 2026-12-10 21:54:33 +0530
Recovered at: 2026-12-10 21:55:01 +0530
Outage duration: 28s
--------------------------------------
2026-12-10 21:55:01,303 INFO sent recovery email for local-web
```

## Running as a systemd service on Linux

The unit file runs healthmon as a `healthmon` user from `/opt/healthmon`, reads the config from `/etc/healthmon` and only allows writing to `/var/log/healthmon`, so set `file = "/var/log/healthmon/healthmon.log"` in `[logging]`.

```bash
# 1. Create the user and install the program
sudo useradd --system --no-create-home --shell /usr/sbin/nologin healthmon
sudo git clone https://github.com/sapphire-clouds/service-health-monitor.git /opt/healthmon
sudo python3 -m venv /opt/healthmon/.venv
sudo /opt/healthmon/.venv/bin/pip install /opt/healthmon
# 2. Create and check the config (edit the services, [smtp] and the log file path)
sudo mkdir -p /etc/healthmon
sudo cp /opt/healthmon/config.example.toml /etc/healthmon/config.toml
sudo nano /etc/healthmon/config.toml
sudo -u healthmon /opt/healthmon/.venv/bin/python -m healthmon --config /etc/healthmon/config.toml --check-config --dry-run
# 3. Store the SMTP password in a file only root can read
echo "HEALTHMON_SMTP_PASSWORD=your-app-password" | sudo tee /etc/healthmon/healthmon.env > /dev/null
sudo chmod 600 /etc/healthmon/healthmon.env
# 4. Install, enable and start the service
sudo cp /opt/healthmon/deploy/healthmon.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now healthmon
sudo systemctl status healthmon
# 5. Read the logs
sudo journalctl -u healthmon -f
sudo tail -f /var/log/healthmon/healthmon.log
```

`sudo systemctl stop healthmon` shuts it down cleanly. If the process crashes, systemd restarts it after 10 seconds. A config error (exit code 2) is not restarted: fix the config, then run `sudo systemctl restart healthmon`.

## Running the tests

```bash
python -m pytest
python -m pytest --cov=healthmon --cov-report=term-missing
```

The tests use a local HTTP server, a local TCP listener and a mocked `smtplib`, so they need no network or mail server. GitHub Actions runs them on Python 3.11 and 3.12 on every push.

## Project structure

```
healthmon/        cli.py, config.py, checks.py, state.py, notifier.py, monitor.py, log.py
tests/            pytest tests for each module
deploy/           healthmon.service (systemd unit)
config.example.toml
pyproject.toml
```

## Limitations and possible improvements

- Only one alert per outage; there are no reminders during long outages.
- The config is read once at startup, so changes need a restart (no reload on SIGHUP).
- Email is the only alert channel, and all services share one list of recipients. Slack or webhook alerts and a JSON status file would be useful additions.
- HTTP checks look only at the status code, not the body or slow response times.
- If the mail server is down for a long time, only the latest unsent email per service is kept.
- On Windows a refused connection takes about two seconds to be reported.
