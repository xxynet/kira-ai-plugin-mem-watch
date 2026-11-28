"""SQLite storage for memory samples.

All DB work runs in a worker thread via ``asyncio.to_thread`` so the event loop
is never blocked. The database lives in the plugin's own data directory.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts INTEGER PRIMARY KEY,
    rss_mb REAL,
    uss_mb REAL,
    python_alloc_mb REAL,
    threads INTEGER,
    gc_counts TEXT,
    gc_objects INTEGER,
    gc_time REAL,
    uptime_s INTEGER,
    msg_count INTEGER
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    event TEXT NOT NULL,
    pid INTEGER NOT NULL,
    rss_mb REAL,
    uptime_s INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS trim_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    pid INTEGER NOT NULL,
    trim_result INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    before_rss_mb REAL,
    after_rss_mb REAL,
    before_uss_mb REAL,
    after_uss_mb REAL,
    rss_released_mb REAL,
    uss_released_mb REAL
);
CREATE INDEX IF NOT EXISTS idx_trim_records_ts ON trim_records(ts);
"""

_TRIM_FIELDS = ("ts", "pid", "trim_result", "duration_ms", "before_rss_mb",
                "after_rss_mb", "before_uss_mb", "after_uss_mb",
                "rss_released_mb", "uss_released_mb")


class SampleStore:
    """Thin async wrapper around a SQLite file holding one row per sample."""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            # Access is serialized by our asyncio lock; allow cross-thread reuse.
            self._conn = sqlite3.connect(
                self._db_path, timeout=10, check_same_thread=False
            )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
        return self._conn

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                await asyncio.to_thread(self._conn.close)
                self._conn = None

    async def add_sample(self, row: dict) -> None:
        async with self._lock:
            await asyncio.to_thread(self._add_sample_sync, row)

    def _add_sample_sync(self, row: dict) -> None:
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO samples "
                "(ts, rss_mb, uss_mb, python_alloc_mb, threads, gc_counts, gc_objects,"
                " gc_time, uptime_s, msg_count) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    int(row.get("ts") or time.time()),
                    row.get("rss_mb"),
                    row.get("uss_mb"),
                    row.get("python_alloc_mb"),
                    row.get("threads"),
                    row.get("gc_counts"),
                    row.get("gc_objects"),
                    row.get("gc_time"),
                    row.get("uptime_s"),
                    row.get("msg_count"),
                ),
            )

    async def query(self, since: int, until: int, limit: int = 20000) -> list[dict]:
        async with self._lock:
            return await asyncio.to_thread(self._query_sync, since, until, limit)

    def _query_sync(self, since: int, until: int, limit: int) -> list[dict]:
        conn = self._connect()
        cur = conn.execute(
            "SELECT ts, rss_mb, uss_mb, python_alloc_mb, threads, gc_counts,"
            " gc_objects, gc_time, uptime_s, msg_count FROM samples"
            " WHERE ts >= ? AND ts <= ? ORDER BY ts ASC LIMIT ?",
            (since, until, limit),
        )
        keys = ("ts", "rss_mb", "uss_mb", "python_alloc_mb", "threads", "gc_counts",
                "gc_objects", "gc_time", "uptime_s", "msg_count")
        return [dict(zip(keys, r)) for r in cur.fetchall()]

    async def stats(self) -> dict:
        """First/last/min/max RSS across the whole table plus row count."""
        async with self._lock:
            return await asyncio.to_thread(self._stats_sync)

    async def add_event(self, event: str, pid: int, sample: dict) -> None:
        async with self._lock:
            await asyncio.to_thread(self._add_event_sync, event, pid, sample)

    def _add_event_sync(self, event: str, pid: int, sample: dict) -> None:
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT INTO events (ts, event, pid, rss_mb, uptime_s) VALUES (?,?,?,?,?)",
                (int(sample.get("ts") or time.time()), event, pid,
                 sample.get("rss_mb"), sample.get("uptime_s")),
            )

    async def query_events(self, since: int, until: int, limit: int = 1000) -> list[dict]:
        """Return the newest events first, including same-second transitions."""
        async with self._lock:
            return await asyncio.to_thread(self._query_events_sync, since, until, limit)

    def _query_events_sync(self, since: int, until: int, limit: int) -> list[dict]:
        rows = self._connect().execute(
            "SELECT id, ts, event, pid, rss_mb, uptime_s FROM events"
            " WHERE ts >= ? AND ts <= ? ORDER BY ts DESC, id DESC LIMIT ?",
            (since, until, limit),
        ).fetchall()
        keys = ("id", "ts", "event", "pid", "rss_mb", "uptime_s")
        return [dict(zip(keys, row)) for row in rows]

    def _stats_sync(self) -> dict:
        conn = self._connect()
        cur = conn.execute(
            "SELECT COUNT(*), MIN(ts), MAX(ts), MIN(rss_mb), MAX(rss_mb) FROM samples"
        )
        count, first_ts, last_ts, min_rss, max_rss = cur.fetchone()
        first_rss = None
        if first_ts is not None:
            row = conn.execute(
                "SELECT rss_mb FROM samples WHERE ts = ?", (first_ts,)
            ).fetchone()
            first_rss = row[0] if row else None
        return {
            "count": count or 0,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "min_rss_mb": min_rss,
            "max_rss_mb": max_rss,
            "first_rss_mb": first_rss,
        }

    async def add_trim_record(self, record: dict) -> dict:
        async with self._lock:
            return await asyncio.to_thread(self._add_trim_record_sync, record)

    def _add_trim_record_sync(self, record: dict) -> dict:
        conn = self._connect()
        with conn:
            cursor = conn.execute(
                f"INSERT INTO trim_records ({','.join(_TRIM_FIELDS)})"
                f" VALUES ({','.join('?' for _ in _TRIM_FIELDS)})",
                tuple(record.get(key) for key in _TRIM_FIELDS),
            )
        return {"id": cursor.lastrowid, **record}

    async def query_trim_records(self, since: int, until: int) -> list[dict]:
        async with self._lock:
            return await asyncio.to_thread(self._query_trim_records_sync, since, until)

    def _query_trim_records_sync(self, since: int, until: int) -> list[dict]:
        rows = self._connect().execute(
            f"SELECT id,{','.join(_TRIM_FIELDS)} FROM trim_records"
            " WHERE ts >= ? AND ts <= ? ORDER BY ts DESC, id DESC LIMIT 1000",
            (since, until),
        ).fetchall()
        return [dict(zip(("id", *_TRIM_FIELDS), row)) for row in rows]

    async def cleanup(self, max_rows: int, max_days: int) -> int:
        """Trim oldest rows beyond the configured limits; return deleted count."""
        if max_rows <= 0 and max_days <= 0:
            return 0
        async with self._lock:
            return await asyncio.to_thread(self._cleanup_sync, max_rows, max_days)

    def _cleanup_sync(self, max_rows: int, max_days: int) -> int:
        conn = self._connect()
        deleted = 0
        with conn:
            for table, key in (("samples", "ts"), ("events", "id"), ("trim_records", "id")):
                if max_days > 0:
                    cutoff = int(time.time()) - max_days * 86400
                    cur = conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
                    deleted += cur.rowcount
                if max_rows > 0:
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE {key} NOT IN"
                        f" (SELECT {key} FROM {table} ORDER BY ts DESC, {key} DESC LIMIT ?)",
                        (max_rows,),
                    )
                    deleted += cur.rowcount
        # VACUUM must run after the deletion transaction has committed.
        free_page = conn.execute("PRAGMA freelist_count").fetchone()[0]
        if free_page > 2000:
            conn.execute("VACUUM")
        return max(deleted, 0)
