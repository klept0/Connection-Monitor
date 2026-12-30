"""
Checks GitHub for a newer version of the connection monitor and installs it.

Files are compared by content (the same hash Git uses), so no version number
is needed. Replaced files are copied to the backup folder first.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "update_state.json"
BACKUP_DIR = "backup"
MAX_FILE = 5 * 1024 * 1024
# Only program files are ever replaced: never settings, logs, or addresses.
PROGRAM_FILE = re.compile(r"[A-Za-z0-9_]+\.py|dashboard\.html|README\.md|CHANGELOG\.md")
SHA = re.compile(r"[0-9a-f]{40}")

log = logging.getLogger("conn_monitor.updater")


class UpdateError(Exception):
    """A problem to show to the user."""


def blob_sha(data: bytes) -> str:
    """The hash Git gives a file, ignoring Windows line endings."""
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "connection-monitor"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(MAX_FILE + 1)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise UpdateError("GitHub is limiting requests. Try again in an hour.") from None
        raise UpdateError(f"GitHub returned an error ({e.code}).") from None
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"Could not reach GitHub: {getattr(e, 'reason', e)}") from None
    if len(data) > MAX_FILE:
        raise UpdateError("A file from GitHub is too large.")
    return data


def _in_git_checkout(folder: str) -> bool:
    while True:
        if os.path.exists(os.path.join(folder, ".git")):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def _install_blocker() -> str | None:
    """Why updates can't be installed from here, or None if they can."""
    if _in_git_checkout(HERE):
        return "This folder is a Git checkout. Update it with git pull."
    if not os.access(HERE, os.W_OK):
        return ("The monitor can't change its program folder. In Docker, get the new code "
                "and build the image again.")
    return None


class Updater:
    def __init__(self, repo: str, branch: str, notify, restart):
        self._repo, self._branch = repo, branch
        self._notify, self._restart = notify, restart
        self._lock = threading.Lock()  # held while checking or installing
        self._state = self._load_state()
        self._remote = {}  # file name -> hash on GitHub
        self.state = "idle"
        self.last_check = self._state.get("last_check")
        self.error = None
        self.version = None
        self.files, self.edited = [], []

    # --- State ------------------------------------------------------------

    @staticmethod
    def _load_state() -> dict:
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("last_check"), (int, float, type(None))):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _save_state(self, **changes) -> None:
        self._state.update(changes)
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self._state, f, indent=2)
        except OSError as e:
            log.error("Could not save %s: %s", STATE_FILE, e)

    def describe(self, enabled: bool) -> dict:
        reason = _install_blocker()
        return {
            "enabled": enabled, "state": self.state, "last_check": self.last_check, "error": self.error,
            "available": bool(self.files), "version": self.version, "files": self.files,
            "edited": self.edited, "can_install": bool(self.files) and reason is None, "reason": reason,
        }

    def due(self, interval: int) -> bool:
        # A clock set back must not stop checks, so a future time counts as due.
        return self.last_check is None or not 0 <= time.time() - self.last_check < interval

    # --- Check ------------------------------------------------------------

    def check(self) -> None:
        """Look for an update. Problems end up in self.error."""
        if not self._lock.acquire(blocking=False):
            return
        self.state = "checking"
        try:
            self._check()
            self.error = None
        except UpdateError as e:
            self.error = str(e)
            log.warning("Update check failed: %s", e)
        except Exception:
            self.error = "The update check failed. See the monitor log."
            log.exception("Update check failed")
        finally:
            self.last_check = time.time()
            self._save_state(last_check=self.last_check)
            self.state = "idle"
            self._lock.release()

    def _check(self) -> None:
        api = f"https://api.github.com/repos/{self._repo}"
        try:
            commit = json.loads(_fetch(f"{api}/commits?sha={quote(self._branch)}&per_page=1"))[0]
            sha = commit["sha"]
            if not SHA.fullmatch(sha):
                raise ValueError("bad commit id")
            version = {
                "sha": sha, "date": commit["commit"]["committer"]["date"],
                "message": commit["commit"]["message"], "url": f"https://github.com/{self._repo}/commit/{sha}",
            }
            # Pinned to that commit, so a push in between can't mix versions.
            listing = json.loads(_fetch(f"{api}/contents?ref={sha}"))
            remote = {f["name"]: f["sha"] for f in listing
                      if f["type"] == "file" and PROGRAM_FILE.fullmatch(f["name"])}
        except (ValueError, KeyError, IndexError, TypeError):
            raise UpdateError("GitHub sent an unexpected answer.") from None
        if "connection_monitor.py" not in remote:
            raise UpdateError("The monitor was not found in the GitHub repository.")

        local = {}
        for name in remote:
            try:
                with open(os.path.join(HERE, name), "rb") as f:
                    local[name] = blob_sha(f.read())
            except FileNotFoundError:
                pass
        files = sorted(n for n in remote if local.get(n) != remote[n])
        installed = self._state.get("installed", {})
        if all(n.endswith(".md") for n in files):
            files = []  # documentation alone isn't worth a restart
            self._save_state(installed={**remote, **local})
        # A file that matches neither GitHub nor what was last installed was
        # changed here. With no record yet, assume it was, to be safe.
        self._remote, self.version = remote, version
        self.files = files
        self.edited = [n for n in files if n in local and local[n] != installed.get(n)]
        if files and self._state.get("notified") != version["sha"]:
            log.info("Update available: %s", version["message"].splitlines()[0])
            self._notify("Connection Monitor Update Available",
                         f"{version['message'].splitlines()[0]}\n{version['url']}\n"
                         + (_install_blocker() or "Install it from the dashboard's Settings page."))
            self._save_state(notified=version["sha"])

    # --- Install ----------------------------------------------------------

    def install(self) -> None:
        """Download, test, and swap in the update, then restart the monitor."""
        if not self._lock.acquire(blocking=False):
            return
        self.state = "installing"
        try:
            self._install()
            self.error = None
        except UpdateError as e:
            self.error = f"Update not installed: {e}"
            log.error("%s", self.error)
        except Exception:
            self.error = "Update not installed. See the monitor log."
            log.exception("Update failed")
        finally:
            self.state = "idle"
            self._lock.release()

    def _install(self) -> None:
        files, version, remote = list(self.files), self.version, dict(self._remote)
        if not files:
            raise UpdateError("There is no update to install.")
        blocker = _install_blocker()
        if blocker:
            raise UpdateError(blocker)
        log.info("Installing update %s: %s", version["sha"][:7], ", ".join(files))

        with tempfile.TemporaryDirectory(prefix="connection-monitor-") as temp:
            # A complete copy of the new version, to test before touching anything.
            staged = os.path.join(temp, "new")
            os.mkdir(staged)
            for name in remote:
                if name in files:
                    data = _fetch(f"https://raw.githubusercontent.com/{self._repo}/{version['sha']}/{name}")
                    if blob_sha(data) != remote[name]:
                        raise UpdateError(f"{name} did not download correctly.")
                    with open(os.path.join(staged, name), "wb") as f:
                        f.write(data)
                else:
                    shutil.copyfile(os.path.join(HERE, name), os.path.join(staged, name))
            self._test(staged, temp)

            backup = os.path.join(HERE, BACKUP_DIR, datetime.now().strftime("%Y-%m-%d_%H%M%S"))
            os.makedirs(backup)
            replaced = []
            try:
                for name in files:
                    target = os.path.join(HERE, name)
                    existed = os.path.exists(target)
                    if existed:
                        shutil.copy2(target, os.path.join(backup, name))
                    # Copy next to the target first: the final swap is then instant.
                    shutil.copyfile(os.path.join(staged, name), target + ".new")
                    replaced.append((name, existed))
                    os.replace(target + ".new", target)
            except OSError as e:
                for name, existed in replaced:
                    target = os.path.join(HERE, name)
                    if existed:
                        shutil.copy2(os.path.join(backup, name), target)
                    elif os.path.exists(target):
                        os.remove(target)
                raise UpdateError(f"Could not replace the files, so the old version was put back ({e}).") from None

        self._save_state(installed=remote)
        self.files, self.edited = [], []
        log.info("Update installed. Previous files are in %s", backup)
        self._notify("Connection Monitor Updated", f"{version['message'].splitlines()[0]}\n{version['url']}")
        self._restart()

    @staticmethod
    def _test(staged: str, cwd: str) -> None:
        """Start the new version far enough to load every module."""
        try:
            result = subprocess.run(
                [sys.executable, "-B", os.path.join(staged, "connection_monitor.py"), "--help"],
                cwd=cwd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"The new version could not be tested ({e}).") from None
        if result.returncode != 0:
            last = (result.stderr or "").strip().splitlines()[-1:] or ["no details"]
            raise UpdateError(f"The new version does not start here: {last[0]}")
