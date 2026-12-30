# Connection Monitor

[![CI](https://github.com/klept0/Connection-Monitor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/klept0/Connection-Monitor/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-0A66C2.svg)](#quick-start)

Watches your internet connection, records outages, latency, and speed, and
notifies you through [Apprise](https://github.com/caronc/apprise) when
something changes. View graphs and change settings in a local web dashboard.

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Docker](#docker)
- [Usage](#usage)
- [Web dashboard](#web-dashboard): [other devices](#opening-it-from-other-devices)
- [Plan speed alerts](#plan-speed-alerts)
- [Updates](#updates)
- [Configuration](#configuration)
- [Run it in the background](#run-it-in-the-background)
- [Where your data lives](#where-your-data-lives)
- [Troubleshooting](#troubleshooting)
- [Tests](#tests)
- [License](#license)

## Features

- 🔌 **Outage detection**: needs 2 failed checks in a row, so one dropped check isn't a false alarm
- 📈 **Latency graphs** for each check host, with failed checks and outages, from the last hour to the last 30 days
- 🚀 **Speed tests** with the Ookla CLI, every 6 hours by default
- 📉 **Plan speed alerts** when download or upload stays below what you pay for
- 🌍 **External IP tracking**: a message when your public address changes
- 🔔 **Notifications** through Apprise: Discord, Telegram, Pushover, email, ntfy, and many more
- 🌐 **Web dashboard** for graphs, settings, and notification addresses
- 🔄 **Update checker** that looks at GitHub on your schedule and can install new versions
- 🐳 **Docker** image definition and Compose file included
- 💓 **Daily heartbeat** message, so you know the monitor itself is running

## Quick start

You need Python 3.10 or newer. The commands below use `python`; on macOS and
Linux, use `python3` if `python` isn't available.

1. Get the code. To use the built-in updater, download the
   [ZIP file](https://github.com/klept0/Connection-Monitor/archive/refs/heads/main.zip)
   and unpack it. If you use Git instead, update with `git pull`:

   ```bash
   git clone https://github.com/klept0/Connection-Monitor.git
   cd Connection-Monitor
   ```

2. Install Apprise:

   ```bash
   python -m pip install -r requirements.txt
   ```

   If pip reports an "externally managed environment", use a virtual
   environment, and run the monitor with its Python:

   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

3. Optional: install the [Ookla Speedtest CLI](https://www.speedtest.net/apps/cli).
   Without it, speed tests are skipped and everything else works.

   | System | Commands |
   | :-- | :-- |
   | Windows | `winget install Ookla.Speedtest.CLI` |
   | macOS | `brew tap teamookla/speedtest`, then `brew install speedtest` |
   | Linux and others | Follow the steps on the [Ookla page](https://www.speedtest.net/apps/cli) |

   The Python `speedtest-cli` package is a different tool and doesn't work here.

4. Start the monitor, then open <http://localhost:8765>:

   ```bash
   python connection_monitor.py
   ```

5. On the dashboard's **Settings** page, add a notification address and set
   your plan speeds. [Apprise's documentation](https://github.com/caronc/apprise#popular-notification-services)
   lists the address format for each service.

## Docker

The image includes Python, Apprise, and the Speedtest CLI. As outside Docker,
running a speed test accepts Ookla's license and privacy terms.

1. Get the code:

   ```bash
   git clone https://github.com/klept0/Connection-Monitor.git
   cd Connection-Monitor
   ```

2. Create a file named `.env` in that folder with a dashboard password and
   your [time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones):

   ```ini
   WEB_PASSWORD=choose-a-password
   TZ=America/New_York
   ```

3. Build and start it, then open <http://localhost:8765>. Any username works
   when signing in:

   ```bash
   docker compose up -d --build
   ```

| Command | What it does |
| :-- | :-- |
| `docker compose logs -f` | Shows the activity log |
| `docker compose exec connection-monitor python /app/connection_monitor.py --test-notify` | Sends a test notification |
| `docker compose exec connection-monitor python /app/connection_monitor.py --speedtest` | Runs one speed test and saves the result |
| `docker compose restart` | Restarts the monitor |
| `docker compose down` | Stops and removes the container. Your data is kept |
| `git pull`, then `docker compose up -d --build` | Updates to the newest version |
| `docker compose cp connection-monitor:/data ./monitor-backup` | Copies your settings and history out |

Without Compose:

```bash
docker build -t connection-monitor .
docker run -d --name connection-monitor --restart unless-stopped -p 127.0.0.1:8765:8765 -e WEB_PASSWORD=choose-a-password -e TZ=America/New_York -v connection-monitor-data:/data connection-monitor
```

Settings, notification addresses, and history are kept in the
`connection-monitor-data` volume. The dashboard still tells you about new
versions, but can't install them in Docker. To open the dashboard from other
devices, change the port in `compose.yaml` to `"8765:8765"` and read
[the warning below](#opening-it-from-other-devices).

> [!IMPORTANT]
> With Docker Desktop on Windows or macOS, speed tests can read far too low,
> because traffic passes through a virtual machine. On one Windows PC, a test
> to the same server gave 894 Mbps outside Docker and 95 Mbps inside. There,
> use the [normal install](#quick-start) if you want plan speed alerts, or turn
> speed tests off in Settings.

> [!NOTE]
> The container starts again after a reboot once Docker is running. On Windows
> and macOS, turn on **Start Docker Desktop when you sign in**.

## Usage

| Command | What it does |
| :-- | :-- |
| `python connection_monitor.py` | Starts the monitor. Stop it with `Ctrl+C` |
| `python connection_monitor.py --test-notify` | Sends a test notification |
| `python connection_monitor.py --speedtest` | Runs one speed test and saves the result |

## Web dashboard

The dashboard is at <http://localhost:8765> while the monitor is running.

- **Overview**: latency, failed checks, outages, and speed tests for the range you pick
- **Settings**: settings, updates, and notification addresses. Most changes
  apply at once, and the page says when a restart is needed

Latency is the time taken to open a connection to each host, measured on
every check.

### Opening it from other devices

By default, only the computer running the monitor can open the dashboard. To
allow other devices, create or edit `settings.json` in the monitor's folder,
then restart the monitor:

```json
{
  "WEB_HOST": "0.0.0.0",
  "WEB_PASSWORD": "choose a password"
}
```

Any username works when signing in. You can also set both as environment
variables; `settings.json` wins if a value is in both places. Without a
password, the dashboard stays on this computer only.

> [!WARNING]
> The connection isn't encrypted. Use this only on a network you trust, and
> don't forward the port to the internet.

## Plan speed alerts

| Setting | Default | Meaning |
| :-- | :-- | :-- |
| `PLAN_DOWNLOAD_MBPS` | `1000` | Download speed of your plan (1000 = 1 Gig) |
| `PLAN_UPLOAD_MBPS` | `1000` | Upload speed of your plan |
| `SPEEDTEST_ALERT_PERCENT` | `70` | A test is slow when it is below this percentage of the plan |
| `SPEEDTEST_SLOW_ALERT_AFTER` | 1 hour | How long tests in a row must be slow before you get a message |
| `SPEEDTEST_RETEST_INTERVAL` | 15 minutes | Time between tests while speed is slow |

With the defaults, you get a message once every test for an hour has been
below 700 Mbps, and another when speed recovers. Download and upload are
tracked separately, and one good test resets the clock. Set a plan speed to
`0` to turn off alerts for that direction.

## Updates

The monitor compares its program files with this repository once a day by
default, and sends you a message when there is a newer version. On the
**Settings** page you can change how often it checks, check now, or choose
**Install and restart**.

Before replacing anything, the updater verifies each download and starts the
new version as a test. The old files are kept in `backup/`. Your settings,
notification addresses, and history are never touched.

> [!NOTE]
> **Install updates automatically** is off by default. With it on, the monitor
> runs whatever is pushed to this repository without asking you. Automatic
> installs are skipped if you have edited the program files.

## Configuration

Change settings on the dashboard. They are saved in `settings.json`, which
overrides the defaults at the top of `connection_monitor.py`. If you edit a
file by hand, restart the monitor.

For safety, some settings can only be changed by hand: `SPEEDTEST_EXE`,
`UPDATE_REPO`, `UPDATE_BRANCH`, `WEB_ENABLED`, `WEB_HOST`, `WEB_PASSWORD`, and
the file names.

Notification addresses are kept in `apprise_urls.txt`, one per line. See
[apprise_urls.example.txt](apprise_urls.example.txt) for the format. You can
use the `APPRISE_URLS` environment variable (comma-separated) instead.

## Run it in the background

With [Docker](#docker), this is already done. Otherwise, start the monitor from
its own folder, because it keeps its files in the current folder.

- **Windows**: in Task Scheduler, create a task with an **At log on** trigger.
  Use `pythonw.exe` as the program, `connection_monitor.py` as the argument,
  and the monitor's folder as **Start in**
- **Linux**: use a systemd service. There is an example at the bottom of
  `connection_monitor.py`
- **macOS or Linux, quick option** (doesn't start again after a reboot):

  ```bash
  nohup python3 connection_monitor.py >/dev/null 2>&1 &
  ```

## Where your data lives

| Path | Contents |
| :-- | :-- |
| `settings.json` | Settings changed from the defaults, and the dashboard password if you set one |
| `apprise_urls.txt` | Notification addresses |
| `latency.db` | Latency history, kept for 30 days by default |
| `speedtest.csv` | One row per speed test |
| `downtime.log` | One line per outage |
| `connection_monitor.log` | Activity log, a new file each day, kept for 7 days |
| `last_known_ip.json` | Last external IP address seen |
| `update_state.json` | Last update check and installed version |
| `backup/` | Program files replaced by updates |

All of these are gitignored.

> [!IMPORTANT]
> `apprise_urls.txt` and `settings.json` can contain passwords and tokens.
> Don't share them.

## Troubleshooting

| Symptom | What to do |
| :-- | :-- |
| No notifications arrive | Choose **Send test notification** on the Settings page, then look in `connection_monitor.log`. |
| `Speedtest CLI not found` | Install the Ookla CLI ([Quick start](#quick-start), step 3), or set `SPEEDTEST_EXE` to its full path. |
| `Another instance of the monitor appears to already be running` | Stop the other copy first. |
| `Could not start the dashboard` | Another program uses the port. Set a different `WEB_PORT` in `settings.json`. |
| The dashboard only opens on the monitor's own computer | Set both `WEB_HOST` and `WEB_PASSWORD` ([details](#opening-it-from-other-devices)). |
| An update made things worse | Stop the monitor, copy the files from the newest `backup/` folder back, and start it again. |

## Tests

```bash
python -m unittest discover tests
```

## License

[MIT](LICENSE)
