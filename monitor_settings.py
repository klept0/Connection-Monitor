"""
Settings for the connection monitor.

The constants at the top of connection_monitor.py are the defaults. Values
changed in the web dashboard are saved to settings.json and override them.
"""

import json
import os
import threading
from urllib.parse import urlsplit

SETTINGS_FILE = "settings.json"

MINUTE, HOUR, DAY = 60, 60 * 60, 24 * 60 * 60


def _int(name, group, label, help_text, low, high, unit="", scale=1, restart=False):
    return {"name": name, "group": group, "label": label, "help": help_text, "type": "int",
            "min": low, "max": high, "unit": unit, "scale": scale,
            "restart": restart, "readonly": False}


def _other(name, group, label, help_text, kind, restart=False, readonly=False):
    return {"name": name, "group": group, "label": label, "help": help_text, "type": kind,
            "min": None, "max": None, "unit": "", "scale": 1,
            "restart": restart, "readonly": readonly}


_FILE_ONLY = "For safety, this can only be changed in settings.json or the script."

SCHEMA = [
    _int("PLAN_DOWNLOAD_MBPS", "Plan speed", "Plan download speed",
         "The download speed you pay for. 0 turns off download alerts.", 0, 100_000, "Mbps"),
    _int("PLAN_UPLOAD_MBPS", "Plan speed", "Plan upload speed",
         "The upload speed you pay for. 0 turns off upload alerts.", 0, 100_000, "Mbps"),
    _int("SPEEDTEST_ALERT_PERCENT", "Plan speed", "Alert threshold",
         "A test is slow when it is below this share of the plan speed.", 1, 100, "% of plan"),
    _int("SPEEDTEST_SLOW_ALERT_AFTER", "Plan speed", "Alert after",
         "How long every test in a row must be slow before you get a message.",
         0, 7 * DAY, "minutes", MINUTE),

    _other("SPEEDTEST_ENABLED", "Speed tests", "Run speed tests",
           "Uses the Ookla Speedtest CLI.", "bool"),
    _int("SPEEDTEST_INTERVAL", "Speed tests", "Test every",
         "Time between tests while speed is normal.", 5 * MINUTE, 30 * DAY, "hours", HOUR),
    _int("SPEEDTEST_RETEST_INTERVAL", "Speed tests", "Retest when slow every",
         "Time between tests while speed is slow. Each test can use over 1 GB on a fast plan.",
         MINUTE, DAY, "minutes", MINUTE),
    _int("SPEEDTEST_FIRST_RUN_DELAY", "Speed tests", "First test after start",
         "Delay before the first test.", 0, DAY, "minutes", MINUTE, restart=True),
    _int("SPEEDTEST_TIMEOUT", "Speed tests", "Test timeout",
         "A test that takes longer than this is stopped.", 30, 600, "seconds"),
    _other("SPEEDTEST_EXE", "Speed tests", "Speedtest program", _FILE_ONLY, "text", readonly=True),

    _int("CHECK_INTERVAL", "Connection checks", "Check every",
         "Time between checks. Each check also records latency.", 1, HOUR, "seconds"),
    _int("SOCKET_TIMEOUT", "Connection checks", "Check timeout",
         "How long to wait for a host to answer.", 1, 30, "seconds"),
    _int("FAILURE_THRESHOLD", "Connection checks", "Failures before an outage",
         "How many checks in a row must fail on every host.", 1, 100, "checks"),
    _int("BACKOFF_AFTER_SECONDS", "Connection checks", "Slow down after",
         "Once an outage lasts this long, checks run less often.", 0, DAY, "seconds"),
    _int("OUTAGE_CHECK_INTERVAL", "Connection checks", "Check every, in a long outage",
         "Time between checks once slowed down.", 1, HOUR, "seconds"),
    _other("PING_HOSTS", "Connection checks", "Hosts to check",
           "One host:port per line, up to 8. You are online if any of them answers.", "list"),

    _other("NOTIFY_ON_DROP", "Alerts and heartbeat", "Notify when the connection drops",
           "You always get a message when it is restored.", "bool"),
    _int("APPRISE_HEARTBEAT_INTERVAL", "Alerts and heartbeat", "Send a heartbeat message every",
         "Tells you the monitor itself is still running.", HOUR, 30 * DAY, "hours", HOUR),
    _int("CONSOLE_HEARTBEAT_INTERVAL", "Alerts and heartbeat", "Write a status line every",
         "Goes to the log file.", MINUTE, DAY, "minutes", MINUTE),

    _int("IP_CHECK_INTERVAL", "External IP", "Check external IP every",
         "It is also checked at startup and after each outage.", MINUTE, 7 * DAY, "minutes", MINUTE),
    _other("IP_CHECK_SERVICES", "External IP", "Lookup services",
           "One http or https address per line, tried in order.", "list"),

    _int("LATENCY_RETENTION_DAYS", "Storage", "Keep latency history for",
         "Older samples are deleted.", 1, 365, "days"),
    _int("LOG_RETENTION_DAYS", "Storage", "Keep log files for",
         "Older daily log files are deleted.", 1, 365, "days", restart=True),

    _other("UPDATE_CHECK_ENABLED", "Updates", "Check for updates",
           "Looks for a newer version on GitHub and sends you a message.", "bool"),
    _int("UPDATE_CHECK_INTERVAL", "Updates", "Check every",
         "Time between update checks.", HOUR, 30 * DAY, "hours", HOUR),
    _other("UPDATE_AUTO_INSTALL", "Updates", "Install updates automatically",
           "Installs and restarts without asking. Skipped if you have edited the program files.", "bool"),
    _other("UPDATE_REPO", "Updates", "GitHub repository", _FILE_ONLY, "text", readonly=True),

    _int("WEB_PORT", "Dashboard and startup", "Dashboard port",
         "The address of this page changes with it.", 1024, 65535, restart=True),
    _other("WEB_ENABLED", "Dashboard and startup", "Run the dashboard",
           "To turn it off, set this to false in settings.json or the script.", "bool", readonly=True),
    _other("WEB_HOST", "Dashboard and startup", "Dashboard address", _FILE_ONLY, "text", readonly=True),
    _int("SINGLE_INSTANCE_LOCK_PORT", "Dashboard and startup", "Single-instance lock port",
         "Local port that stops the monitor from running twice.", 1024, 65535, restart=True),
]
BY_NAME = {item["name"]: item for item in SCHEMA}
# Settings that settings.json may hold but the dashboard never shows.
FILE_ONLY = {"WEB_PASSWORD"}


def _parse_host(text: str) -> tuple[str, int]:
    host, sep, port = text.strip().rpartition(":")
    host = host.strip("[]")
    if not sep or not host or any(c.isspace() for c in host):
        raise ValueError(f"'{text}' is not in host:port form")
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"'{text}' needs a port from 1 to 65535")
    return host, int(port)


def host_label(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def parse_value(name: str, value):
    """Check a JSON value and convert it to what the monitor uses."""
    kind = BY_NAME[name]["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("Must be on or off")
        return value
    if kind == "int":
        item = BY_NAME[name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Must be a whole number")
        if not item["min"] <= value <= item["max"]:
            scale = item["scale"]
            raise ValueError(f"Must be from {item['min'] / scale:g} to {item['max'] / scale:g} {item['unit']}".strip())
        return value
    if kind == "text":
        if value is not None and not isinstance(value, str):
            raise ValueError("Must be text")
        return value or None
    # list
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("Must be a list of lines")
    lines = list(dict.fromkeys(v.strip() for v in value if v.strip()))
    if not 1 <= len(lines) <= 8:
        raise ValueError("Enter 1 to 8 lines")
    if name == "PING_HOSTS":
        return [_parse_host(line) for line in lines]
    for line in lines:
        parts = urlsplit(line)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"'{line}' is not an http or https address")
    return lines


def to_json(name: str, value):
    if name == "PING_HOSTS":
        return [host_label(h, p) for h, p in value]
    return value


class Settings:
    """Applies saved settings to the monitor's module-level constants."""

    def __init__(self, target: dict):
        self._target = target
        self._lock = threading.Lock()
        self._defaults = {name: target[name] for name in BY_NAME}
        self._saved = {}
        self.problems = []  # reported once logging is set up
        self.version = 0    # goes up on every change
        self._load()
        # Values in use since startup, to tell which changes need a restart.
        self._at_start = {n: target[n] for n, item in BY_NAME.items() if item["restart"]}

    def _load(self) -> None:
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("it should hold a JSON object")
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self.problems.append(f"Could not read {SETTINGS_FILE}, using defaults: {e}")
            return
        for name, value in data.items():
            if name in FILE_ONLY:
                if isinstance(value, str):
                    self._saved[name] = self._target[name] = value
                else:
                    self.problems.append(f"Ignoring {name} in {SETTINGS_FILE}: Must be text")
                continue
            if name not in BY_NAME:
                self.problems.append(f"Ignoring unknown setting {name} in {SETTINGS_FILE}")
                continue
            try:
                self._target[name] = parse_value(name, value)
                self._saved[name] = value
            except ValueError as e:
                self.problems.append(f"Ignoring {name} in {SETTINGS_FILE}: {e}")

    def describe(self) -> dict:
        with self._lock:
            items = [
                {**item,
                 "value": to_json(item["name"], self._target[item["name"]]),
                 "default": to_json(item["name"], self._defaults[item["name"]])}
                for item in SCHEMA
            ]
            return {"settings": items, "restart_pending": self._restart_pending()}

    def _restart_pending(self) -> list[str]:
        return [n for n, value in self._at_start.items() if self._target[n] != value]

    def update(self, values: dict) -> dict:
        """Save and apply changes. Returns {name: error}; if any, nothing is saved."""
        errors, parsed = {}, {}
        for name, value in values.items():
            item = BY_NAME.get(name)
            if item is None:
                errors[name] = "Unknown setting"
            elif item["readonly"]:
                errors[name] = "This can't be changed from the dashboard"
            else:
                try:
                    parsed[name] = self._defaults[name] if value is None else parse_value(name, value)
                except ValueError as e:
                    errors[name] = str(e)
        if errors:
            return errors

        with self._lock:
            saved = dict(self._saved)
            for name, value in parsed.items():
                if value == self._defaults[name]:
                    saved.pop(name, None)
                else:
                    saved[name] = to_json(name, value)
            # Write a new file, then swap it in, so a crash can't leave half a file.
            temp = SETTINGS_FILE + ".tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=2)
            os.replace(temp, SETTINGS_FILE)
            self._saved = saved
            self._target.update(parsed)
            self.version += 1
        return {}

    def restart_pending(self) -> list[str]:
        with self._lock:
            return self._restart_pending()
