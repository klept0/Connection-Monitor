"""Latency history in a small SQLite database, plus readers for the other logs."""

import csv
import logging
import math
import re
import sqlite3
import threading
from datetime import datetime

DB_FILE = "latency.db"
MAX_POINTS = 360  # most points per host in one graph

# Every sample is kept for two days. Longer graphs use summaries, which stay
# small and fast however long the history is: one row per host per 5 minutes,
# and an hourly count of samples per millisecond for the 95th percentile.
RAW_RANGE = 24 * 60 * 60
RAW_RETENTION = 2 * RAW_RANGE
SLOT = 5 * 60
HOUR = 60 * 60

log = logging.getLogger("conn_monitor.latency")


class LatencyStore:
    """Every public method is safe to call from any thread. Write errors are
    logged and swallowed: losing history must never stop the monitor."""

    def __init__(self, path: str = DB_FILE):
        self._path = path
        self._lock = threading.Lock()
        self._db = None
        self._error_logged = False
        self._last_prune = 0.0
        try:
            self._db = sqlite3.connect(path, check_same_thread=False, timeout=5)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript("""
                -- ms is NULL for a failed check
                CREATE TABLE IF NOT EXISTS latency (
                    ts REAL NOT NULL, host TEXT NOT NULL, ms REAL,
                    PRIMARY KEY (ts, host)) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS summary (
                    ts INTEGER NOT NULL, host TEXT NOT NULL, samples INTEGER NOT NULL,
                    answered INTEGER NOT NULL, total REAL NOT NULL, low REAL, high REAL,
                    PRIMARY KEY (ts, host)) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS spread (
                    ts INTEGER NOT NULL, host TEXT NOT NULL, ms INTEGER NOT NULL, samples INTEGER NOT NULL,
                    PRIMARY KEY (ts, host, ms)) WITHOUT ROWID;
            """)
            self._db.commit()
        except sqlite3.Error as e:
            log.error("Latency history is off, could not open %s: %s", path, e)
            self._db = None

    def add(self, ts: float, results: dict, retention_days: int) -> None:
        if self._db is None:
            return
        try:
            with self._lock, self._db:
                self._db.executemany(
                    "INSERT OR REPLACE INTO latency VALUES (?, ?, ?)",
                    [(ts, host, ms) for host, ms in results.items()],
                )
                self._db.executemany(
                    "INSERT INTO summary VALUES (:slot, :host, 1, :ok, :ms0, :ms, :ms)"
                    " ON CONFLICT DO UPDATE SET samples = samples + 1, answered = answered + :ok,"
                    " total = total + :ms0, low = MIN(IFNULL(low, :ms), IFNULL(:ms, low)),"
                    " high = MAX(IFNULL(high, :ms), IFNULL(:ms, high))",
                    [{"slot": int(ts // SLOT) * SLOT, "host": host, "ok": ms is not None, "ms": ms, "ms0": ms or 0}
                     for host, ms in results.items()],
                )
                self._db.executemany(
                    "INSERT INTO spread VALUES (?, ?, ?, 1)"
                    " ON CONFLICT DO UPDATE SET samples = samples + 1",
                    [(int(ts // HOUR) * HOUR, host, round(ms)) for host, ms in results.items() if ms is not None],
                )
                if ts - self._last_prune >= HOUR:
                    self._db.execute("DELETE FROM latency WHERE ts < ?", (ts - RAW_RETENTION,))
                    for table in ("summary", "spread"):
                        self._db.execute(f"DELETE FROM {table} WHERE ts < ?", (ts - retention_days * 86400,))
                    self._last_prune = ts
            self._error_logged = False
        except sqlite3.Error as e:
            if not self._error_logged:  # once per failure streak, not every 5 seconds
                log.error("Could not save latency: %s", e)
                self._error_logged = True

    def history(self, start: float, end: float, hosts: list[str]) -> tuple[float, list[dict]]:
        """Return (bucket seconds, per-host points and stats) for a time range."""
        raw = end - start <= RAW_RANGE + 60
        bucket = max(5, math.ceil((end - start) / MAX_POINTS))
        if not raw:
            bucket = math.ceil(bucket / SLOT) * SLOT
        series = {h: {"host": h, "points": [], "stats": _stats(0, 0)} for h in hosts}
        if self._db is None:
            return bucket, list(series.values())
        # A separate connection, so a long read doesn't hold up the monitor.
        db = sqlite3.connect(self._path, timeout=5)
        try:
            columns, table = (
                ("SUM(ms), MIN(ms), MAX(ms), COUNT(*), COUNT(ms)", "latency") if raw else
                ("SUM(total), MIN(low), MAX(high), SUM(samples), SUM(answered)", "summary"))
            for host, b, total, low, high, samples, answered in db.execute(
                f"SELECT host, CAST(ts / ? AS INTEGER) AS b, {columns}"
                f" FROM {table} WHERE ts BETWEEN ? AND ? GROUP BY host, b ORDER BY host, b",
                (bucket, start, end),
            ):
                entry = series.setdefault(host, {"host": host, "points": [], "stats": _stats(0, 0)})
                entry["points"].append([
                    (b + 0.5) * bucket, _round(total / answered) if answered else None,
                    _round(low), _round(high), round(100 * (samples - answered) / samples, 2),
                ])
            for host, total, low, high, samples, answered in db.execute(
                f"SELECT host, {columns} FROM {table} WHERE ts BETWEEN ? AND ? GROUP BY host", (start, end),
            ).fetchall():
                if host in series:
                    series[host]["stats"] = _stats(
                        samples, answered, total / answered if answered else None, low, high,
                        self._p95(db, raw, host, start, end))
        finally:
            db.close()
        return bucket, list(series.values())

    @staticmethod
    def _p95(db, raw: bool, host: str, start: float, end: float) -> float | None:
        source, weight = ("latency", "1") if raw else ("spread", "samples")
        # Running total from fastest to slowest; the answer is where it passes 95%.
        row = db.execute(
            f"SELECT ms FROM (SELECT ms, SUM(n) OVER (ORDER BY ms) AS seen, SUM(n) OVER () AS answered"
            f"  FROM (SELECT ms, SUM({weight}) AS n FROM {source}"
            f"        WHERE ts BETWEEN ? AND ? AND host = ? AND ms IS NOT NULL GROUP BY ms))"
            f" WHERE seen >= 0.95 * answered ORDER BY ms LIMIT 1", (start, end, host)).fetchone()
        return row[0] if row else None

    def close(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.close()
                self._db = None


def _round(value):
    return None if value is None else round(value, 2)


def _stats(samples: int, answered: int, avg=None, low=None, high=None, p95=None) -> dict:
    return {
        "avg": _round(avg), "min": _round(low), "max": _round(high), "p95": _round(p95),
        "loss_pct": round(100 * (samples - answered) / samples, 2) if samples else None,
        "samples": samples,
    }


def _epoch(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()


def read_speedtests(path: str, start: float, end: float) -> list[dict]:
    """Speed tests in a time range. Broken rows and impossible speeds are skipped."""
    found = []
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    item = {
                        "t": _epoch(row["timestamp"]),
                        "download": float(row["download_mbps"]), "upload": float(row["upload_mbps"]),
                        "ping": float(row["ping_ms"]), "jitter": float(row["jitter_ms"]),
                        "packet_loss": row["packet_loss"], "server": row["server"], "url": row["result_url"],
                    }
                except (KeyError, TypeError, ValueError):
                    continue
                if start <= item["t"] <= end and item["download"] >= 0 and item["upload"] >= 0:
                    found.append(item)
    except OSError:
        pass
    return found


_OUTAGE = re.compile(r"Down: (\S+ \S+)\s+->\s+(\S+ \S+)\s+\|")


def read_outages(path: str, start: float, end: float) -> list[dict]:
    """Completed outages that overlap a time range."""
    found = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                match = _OUTAGE.search(line)
                if not match:
                    continue
                try:
                    down, up = _epoch(match[1]), _epoch(match[2])
                except ValueError:
                    continue
                if up >= start and down <= end:
                    found.append({"start": down, "end": up})
    except OSError:
        pass
    return found
