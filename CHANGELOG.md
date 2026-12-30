# Changelog

Notable changes to the connection monitor, newest first. The project has
no version numbers, so entries are grouped by the date they were published.

## 2026-12-30

### Added

- Docker: `Dockerfile` and `compose.yaml`, with the Speedtest CLI included
- `WEB_HOST` and `WEB_PASSWORD` can be set as environment variables
- Update checker: looks at GitHub at an interval you choose, notifies you, and
  installs a new version from the dashboard, or automatically if you turn
  that on
- Restart button in the dashboard
- Tests, and CI on Windows, macOS, and Linux
- Web dashboard at `http://localhost:8765` with graphs for latency, failed
  checks, and speed tests, and a page to change settings and notification
  addresses
- Latency history for each check host, kept for 30 days by default
- `settings.json`, which holds settings changed from the defaults
- Ookla speed test every 6 hours, with results logged to `speedtest.csv`
- Plan speed settings for download and upload, with a notification when
  either stays below a percentage of the plan for a set time, and another
  when it recovers
- `--speedtest` option to run a single speed test on demand
- Latest speed test result in the daily heartbeat notification
- README setup and long-term run instructions for Windows, macOS, and Linux
- This changelog

### Changed

- The monitor moved from the `Python` repository to its own repository
- All hosts are checked at the same time, so outages are confirmed sooner
- The monitor now needs its other `.py` files and `dashboard.html` in the
  same folder
- `gitignore` is now `.gitignore`, so its rules take effect, and it
  covers `speedtest.csv`

### Fixed

- The "Speedtest CLI not found" message now gives install steps for the
  current operating system instead of always suggesting `winget`
- Invalid negative speed test results are ignored

## 2026-07-20

Initial release.

### Added

- Outage detection, with each outage logged to `downtime.log`
- Apprise notifications for restored connections, external IP changes,
  and a daily heartbeat
- `--test-notify` option to check the notification setup
- Slower checks during long outages, a single-instance lock, and daily
  log rotation
