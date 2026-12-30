"""
Tests for the connection monitor. Run from the repository folder with:
    python -m unittest discover tests
Nothing here uses the internet or sends notifications.
"""

import base64
import json
import math
import os
import random
import shutil
import sys
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ.pop("APPRISE_URLS", None)
# The monitor writes its files to the current folder, so use an empty one.
WORK = tempfile.mkdtemp(prefix="monitor-tests-")
os.chdir(WORK)

import connection_monitor as cm  # noqa: E402
import dashboard  # noqa: E402
import latency_store  # noqa: E402
import updater  # noqa: E402

cm.log.setLevel("CRITICAL")


def tearDownModule():
    os.chdir(REPO)
    cm.logging.shutdown()
    shutil.rmtree(WORK, ignore_errors=True)


def speeds(download, upload):
    return {"timestamp": "t", "download_mbps": download, "upload_mbps": upload, "ping_ms": 1,
            "jitter_ms": 1, "server": "s", "result_url": "u"}


class SlowSpeedTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        patch = mock.patch.object(cm, "send_notification", lambda title, body: self.sent.append(title))
        patch.start()
        self.addCleanup(patch.stop)
        self.trackers = [cm.SlowSpeedTracker("Download", "download_mbps", "PLAN_DOWNLOAD_MBPS"),
                         cm.SlowSpeedTracker("Upload", "upload_mbps", "PLAN_UPLOAD_MBPS")]

    def feed(self, *tests):
        for minute, download, upload in tests:
            for tracker in self.trackers:
                tracker.update(speeds(download, upload), minute * 60)

    def test_alerts_once_after_an_hour_then_recovers(self):
        self.feed((0, 500, 900), (15, 500, 900), (45, 500, 900))
        self.assertEqual(self.sent, [])
        self.feed((60, 500, 900), (75, 500, 900))
        self.assertEqual(self.sent, ["Internet Download Speed Below Plan"])
        self.feed((90, 700, 900))
        self.assertEqual(self.sent[1:], ["Internet Download Speed Recovered"])

    def test_one_good_test_resets_the_clock(self):
        self.feed((0, 900, 300), (45, 900, 300), (55, 900, 900), (65, 900, 300), (110, 900, 300))
        self.assertEqual(self.sent, [])

    def test_directions_are_separate(self):
        self.feed((0, 500, 900), (30, 900, 300), (60, 500, 900), (90, 900, 300))
        self.assertEqual(self.sent, [])

    def test_zero_plan_turns_alerts_off(self):
        with mock.patch.object(cm, "PLAN_UPLOAD_MBPS", 0):
            self.feed((0, 900, 1), (120, 900, 1))
        self.assertEqual(self.sent, [])


class SpeedtestTests(unittest.TestCase):
    def run_with_upload(self, bandwidth):
        output = {"type": "result", "download": {"bandwidth": 1e8}, "upload": {"bandwidth": bandwidth},
                  "ping": {"latency": 1, "jitter": 1}, "server": {"name": "n", "location": "l"}}
        done = types.SimpleNamespace(stdout=json.dumps(output), stderr="", returncode=0)
        with mock.patch.object(cm, "find_speedtest_exe", lambda: "x"), \
                mock.patch.object(cm.subprocess, "run", lambda *a, **k: done):
            return cm.run_speedtest()

    def test_impossible_result_is_ignored(self):
        self.assertIsNone(self.run_with_upload(-9.2e18))
        self.assertEqual(self.run_with_upload(1e8)["upload_mbps"], 800)

    def test_install_hint_matches_the_system(self):
        for platform, expected in (("win32", "winget"), ("darwin", "brew"), ("linux", "speedtest.net")):
            with mock.patch.object(sys, "platform", platform):
                self.assertIn(expected, cm.speedtest_install_hint())


class MainLoopTests(unittest.TestCase):
    def run_main(self, until, probe, on_tick=lambda now, app: None, result=lambda now: speeds(900, 900)):
        """Run the real main loop on a fake clock. Returns (result, titles sent, speed test minutes)."""
        clock, sent, tests, apps = [0.0], [], [], []

        class App(cm.MonitorApp):
            def __init__(self):
                super().__init__()
                apps.append(self)
                self.run_update_checks = lambda: None
                real = self.restart_requested

                def wait(seconds):
                    clock[0] += seconds
                    if clock[0] > until:
                        raise KeyboardInterrupt
                    on_tick(clock[0], self)
                    return real.is_set()
                self.restart_requested = types.SimpleNamespace(wait=wait, set=real.set, is_set=real.is_set)

        def speedtest():
            tests.append(round(clock[0] / 60))
            return result(clock[0])

        fake_time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0])
        with mock.patch.multiple(
                cm, MonitorApp=App, time=fake_time, WEB_ENABLED=False, run_speedtest=speedtest,
                find_speedtest_exe=lambda: "x", check_for_ip_change=lambda *a, **k: "192.0.2.1",
                probe_hosts=lambda: {"h:1": probe(clock[0])}, _install_signal_handlers=lambda: None,
                acquire_instance_lock=lambda: types.SimpleNamespace(close=lambda: None),
                send_notification=lambda title, body: sent.append(title) or True):
            restarted = cm.main()
        return restarted, sent, tests

    def test_outage_and_slow_speed(self):
        restarted, sent, tests = self.run_main(
            until=12 * 3600, probe=lambda t: None if 1500 < t < 1600 else 5.0,
            result=lambda t: speeds(500 if t < 3 * 3600 else 900, 900))
        self.assertFalse(restarted)
        self.assertEqual(sent, ["Connection Monitor Started", "Internet Connection Restored",
                                "Internet Download Speed Below Plan", "Internet Download Speed Recovered"])
        self.assertEqual(tests[:4], [5, 20, 35, 50])
        self.assertEqual(tests[-1] - tests[-2], 360)

    def test_restart_request_ends_the_loop(self):
        restarted, _, _ = self.run_main(
            until=600, probe=lambda t: 5.0, on_tick=lambda t, app: t > 100 and app.restart_requested.set())
        self.assertTrue(restarted)

    def test_requested_speed_test_runs(self):
        _, _, tests = self.run_main(
            until=200, probe=lambda t: 5.0, on_tick=lambda t, app: t == 100 and app.speedtest_requested.set())
        self.assertEqual(tests, [2])


class LatencyStoreTests(unittest.TestCase):
    def test_raw_and_summary_match_the_samples(self):
        rng = random.Random(1)
        store = latency_store.LatencyStore("accuracy.db")
        self.addCleanup(store.close)
        now, values = time.time() // 3600 * 3600, []
        for i in range(2000):
            ms = None if rng.random() < 0.05 else 10 + rng.expovariate(0.2)
            values.append(ms)
            store.add(now - 10000 + i * 5, {"a:53": ms, "dead:1": None}, 30)
        good = sorted(v for v in values if v is not None)
        for seconds in (20_000, 200_000):  # raw samples, then summaries
            _, hosts = store.history(now - seconds, now + 1, ["a:53", "new:1"])
            stats = {h["host"]: h["stats"] for h in hosts}
            a = stats["a:53"]
            self.assertEqual(a["samples"], 2000)
            self.assertAlmostEqual(a["avg"], sum(good) / len(good), delta=0.02)
            self.assertAlmostEqual(a["min"], good[0], delta=0.01)
            self.assertAlmostEqual(a["max"], good[-1], delta=0.01)
            self.assertAlmostEqual(a["p95"], good[math.ceil(0.95 * len(good)) - 1], delta=0.6)
            self.assertAlmostEqual(a["loss_pct"], 100 * (2000 - len(good)) / 2000, delta=0.01)
            self.assertEqual((stats["dead:1"]["avg"], stats["dead:1"]["loss_pct"]), (None, 100))
            self.assertEqual(stats["new:1"]["samples"], 0)

    def test_old_samples_are_deleted(self):
        store = latency_store.LatencyStore("prune.db")
        self.addCleanup(store.close)
        now = time.time()
        store.add(now - 40 * 86400, {"a:53": 1.0}, 30)
        store.add(now, {"a:53": 1.0}, 30)
        for table in ("latency", "summary", "spread"):
            self.assertEqual(store._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (1,))


class ApiTests(unittest.TestCase):
    def setUp(self):
        with open("apprise_urls.txt", "w") as f:
            f.write("# keep me\njson://user:SECRETPW@example.com/a\n")
        cm.APPRISE_URLS = cm._load_apprise_urls()
        self.app = cm.MonitorApp()
        self.app.connected = True
        self.addCleanup(self.app.store.close)
        self.port = self.serve("")

    def serve(self, password):
        server = dashboard.start(self.app, "127.0.0.1", 0, password)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, path, body=None, headers=None, port=None):
        sent = {} if body is None else {"X-Requested-With": "connection-monitor", "Content-Type": "application/json"}
        sent = {k: v for k, v in {**sent, **(headers or {})}.items() if v is not None}
        request = urllib.request.Request(f"http://127.0.0.1:{port or self.port}{path}",
                                         None if body is None else json.dumps(body).encode(), sent)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def save(self, **values):
        return self.call("/api/settings", {"values": values})

    def test_other_sites_are_refused(self):
        self.assertEqual(self.call("/api/status", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call("/api/restart", {}, {"X-Requested-With": None})[0], 403)
        self.assertEqual(self.call("/api/restart", {}, {"Content-Type": "text/plain"})[0], 415)
        self.assertFalse(self.app.restart_requested.is_set())
        for path in ("/settings.json", "/../connection_monitor.py", "/apprise_urls.txt"):
            self.assertEqual(self.call(path)[0], 404)

    def test_password(self):
        port = self.serve("pw")

        def status(password):
            token = base64.b64encode(f"me:{password}".encode()).decode()
            return self.call("/api/status", headers={"Authorization": f"Basic {token}"}, port=port)[0]
        self.assertEqual(self.call("/api/status", port=port)[0], 401)
        self.assertEqual((status("wrong"), status("pw")), (401, 200))

    def test_no_password_means_this_computer_only(self):
        server = dashboard.start(self.app, "0.0.0.0", 0, "")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_settings_apply_save_and_reset(self):
        self.assertEqual(self.save(CHECK_INTERVAL=10, PLAN_DOWNLOAD_MBPS=500)[0], 200)
        self.assertEqual((cm.CHECK_INTERVAL, cm.slow_limit(cm.PLAN_DOWNLOAD_MBPS)), (10, 350))
        with open("settings.json") as f:
            self.assertEqual(json.load(f), {"CHECK_INTERVAL": 10, "PLAN_DOWNLOAD_MBPS": 500})
        self.assertEqual(self.save(WEB_PORT=9999)[1], {"restart_pending": ["WEB_PORT"]})
        self.save(CHECK_INTERVAL=None, PLAN_DOWNLOAD_MBPS=None, WEB_PORT=None)
        self.assertEqual((cm.CHECK_INTERVAL, cm.PLAN_DOWNLOAD_MBPS), (5, 1000))
        with open("settings.json") as f:
            self.assertEqual(json.load(f), {})

    def test_bad_settings_change_nothing(self):
        for name, value in (
                ("CHECK_INTERVAL", 0), ("CHECK_INTERVAL", True), ("CHECK_INTERVAL", 1.5), ("NOTIFY_ON_DROP", 1),
                ("PING_HOSTS", []), ("PING_HOSTS", ["a:99999"]), ("IP_CHECK_SERVICES", ["file:///etc/passwd"]),
                ("SPEEDTEST_EXE", "calc.exe"), ("WEB_HOST", "0.0.0.0"), ("WEB_PASSWORD", "x"),
                ("UPDATE_REPO", "evil/repo"), ("LOG_FILE", "x")):
            with self.subTest(name=name, value=value):
                status, body = self.save(**{name: value, "SOCKET_TIMEOUT": 9})
                self.assertEqual((status, list(body["errors"])), (400, [name]))
        self.assertEqual(cm.SOCKET_TIMEOUT, 3)

    def test_notification_addresses(self):
        _, body = self.call("/api/notifications")
        self.assertEqual(body["source"], "file")
        self.assertNotIn("SECRETPW", json.dumps(body))
        self.assertEqual(self.call("/api/notifications", {"add": ["json://a\nb"]})[0], 400)
        self.assertEqual(self.call("/api/notifications", {"remove": ["unknown"]})[0], 400)
        status, _ = self.call("/api/notifications", {"add": ["json://example.org"], "remove": [body["urls"][0]["id"]]})
        self.assertEqual((status, cm.APPRISE_URLS), (200, ["json://example.org"]))
        with open("apprise_urls.txt") as f:
            self.assertEqual(f.read(), "# keep me\njson://example.org\n")

    def test_actions(self):
        with mock.patch.object(cm, "find_speedtest_exe", lambda: "x"):
            self.assertEqual(self.call("/api/speedtest", {})[0], 202)
            self.assertEqual(self.call("/api/speedtest", {})[0], 409)
        self.assertEqual(self.call("/api/update/install", {})[0], 409)
        self.assertEqual(self.call("/api/history?range=abc")[0], 400)
        self.assertEqual(self.call("/api/restart", {})[0], 202)
        self.assertTrue(self.app.restart_requested.is_set())


class UpdaterTests(unittest.TestCase):
    """Installs into a copy of the program, from a pretend GitHub."""

    def setUp(self):
        self.program = tempfile.mkdtemp(dir=WORK)
        self.github = {}
        for name in os.listdir(REPO):
            if updater.PROGRAM_FILE.fullmatch(name):
                shutil.copy(os.path.join(REPO, name), self.program)
                with open(os.path.join(REPO, name), "rb") as f:
                    self.github[name] = f.read().replace(b"\r\n", b"\n")
        self.corrupt = False
        if os.path.exists(updater.STATE_FILE):
            os.remove(updater.STATE_FILE)
        for name, value in (("HERE", self.program), ("_fetch", self.fetch), ("_in_git_checkout", lambda f: False)):
            patch = mock.patch.object(updater, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.sent, self.restarts = [], []
        self.updater = self.new_updater()

    def new_updater(self):
        return updater.Updater("me/repo", "main", lambda title, body: self.sent.append(title),
                               lambda: self.restarts.append(1))

    def fetch(self, url):
        if "/commits?" in url:
            return json.dumps([{"sha": "a" * 40, "commit": {"message": "New thing\n\nMore",
                                                            "committer": {"date": "2026-12-30T00:00:00Z"}}}]).encode()
        if "/contents?" in url:
            listing = [{"type": "file", "name": n, "sha": updater.blob_sha(d)} for n, d in self.github.items()]
            listing.append({"type": "file", "name": "apprise_urls.txt", "sha": "0" * 40})
            return json.dumps(listing).encode()
        return self.github[url.rsplit("/", 1)[1]] + (b"x" if self.corrupt else b"")

    def read(self, name):
        with open(os.path.join(self.program, name), "rb") as f:
            return f.read()

    def check(self, *expected):
        self.updater.check()
        self.assertIsNone(self.updater.error)
        self.assertEqual(self.updater.files, list(expected))

    def test_read_only_program_folder_blocks_install(self):
        self.github["dashboard.py"] += b"\n# new\n"
        with mock.patch.object(updater.os, "access", return_value=False):
            self.updater.check()
            self.assertFalse(self.updater.describe(True)["can_install"])
            self.updater.install()
        self.assertIn("Docker", self.updater.error)
        self.assertNotEqual(self.read("dashboard.py"), self.github["dashboard.py"])

    def test_install(self):
        self.check()
        old = self.read("dashboard.py")
        self.github["dashboard.py"] += b"\n# new\n"
        self.github["extra.py"] = b"VALUE = 1\n"
        self.check("dashboard.py", "extra.py")
        self.assertEqual(self.updater.edited, [])
        self.updater.install()
        self.assertIsNone(self.updater.error)
        self.assertEqual(self.read("dashboard.py"), self.github["dashboard.py"])
        self.assertEqual(self.read("extra.py"), b"VALUE = 1\n")
        backup = os.path.join(self.program, "backup")
        with open(os.path.join(backup, os.listdir(backup)[0], "dashboard.py"), "rb") as f:
            self.assertEqual(f.read(), old)
        self.assertEqual((self.sent, self.restarts),
                         (["Connection Monitor Update Available", "Connection Monitor Updated"], [1]))
        self.assertFalse(os.path.exists(os.path.join(self.program, "apprise_urls.txt")))
        self.check()

    def test_bad_updates_change_nothing(self):
        before = self.read("dashboard.py")
        self.github["dashboard.py"] += b"\nraise SystemExit('broken')\n"
        self.check("dashboard.py")
        self.updater.install()
        self.assertIn("does not start", self.updater.error)
        self.corrupt = True
        self.updater.install()
        self.assertIn("did not download correctly", self.updater.error)
        self.assertEqual((self.read("dashboard.py"), self.restarts), (before, []))

    def test_failed_swap_is_undone(self):
        before = self.read("dashboard.py")
        self.github["dashboard.py"] += b"\n# new\n"
        self.github["updater.py"] += b"\n# new\n"
        self.check("dashboard.py", "updater.py")
        real = os.replace

        def replace(source, target):
            if target.endswith("updater.py"):
                raise PermissionError("in use")
            real(source, target)
        with mock.patch.object(updater.os, "replace", replace):
            self.updater.install()
        self.assertIn("old version was put back", self.updater.error)
        self.assertEqual((self.read("dashboard.py"), self.restarts), (before, []))

    def test_local_edits_are_reported(self):
        self.check()
        with open(os.path.join(self.program, "dashboard.py"), "ab") as f:
            f.write(b"\n# mine\n")
        self.check("dashboard.py")
        self.assertEqual(self.updater.edited, ["dashboard.py"])

    def test_documentation_alone_is_not_an_update(self):
        self.github["README.md"] = b"changed"
        self.check()

    def test_notifies_once_per_version(self):
        self.github["dashboard.py"] += b"\n# new\n"
        self.check("dashboard.py")
        self.updater = self.new_updater()
        self.check("dashboard.py")
        self.assertEqual(self.sent, ["Connection Monitor Update Available"])


if __name__ == "__main__":
    unittest.main()
