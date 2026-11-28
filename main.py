"""KiraAI Memory Watch plugin.

Periodically samples process memory metrics (RSS/USS/threads/gc), stores them
in a plugin-local SQLite database, exposes a dark-themed WebUI chart page and
optionally pushes threshold alerts to a configured session.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from core.chat import MessageChain
from core.plugin import (
    BasePlugin,
    PageMenu,
    PluginPage,
    logger,
    on,
    register,
)

try:
    from .metrics import collect_sample, parse_gc_counts
    from .storage import SampleStore
    from .memory_trim import TrimUnsupported, trim_memory, trim_support
except ImportError:  # direct import (tests)
    from metrics import collect_sample, parse_gc_counts
    from storage import SampleStore
    from memory_trim import TrimUnsupported, trim_memory, trim_support

PLUGIN_ID = "kira-ai-plugin-mem-watch"

DEFAULT_CONFIG = {
    "sample_interval": 300,
    "enable_tracemalloc": False,
    "enable_gc_objects": False,
    "gc_objects_interval": 6,
    "max_rows": 100000,
    "max_days": 30,
    "alert_enabled": False,
    "alert_session": "",
    "alert_rss_mb": 600.0,
    "alert_growth_mb_h": 10.0,
    "alert_cooldown_min": 60,
}

RANGE_PRESETS: dict[str, int] = {
    "6h": 6 * 3600,
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "all": 0,
}


def _num(cfg: dict, key: str, minimum=None) -> float:
    value = cfg.get(key, DEFAULT_CONFIG[key])
    try:
        value = float(value)
    except (TypeError, ValueError):
        logger.warning(f"[{PLUGIN_ID}] config {key}={value!r} is not a number, using default")
        value = float(DEFAULT_CONFIG[key])
    if minimum is not None and value < minimum:
        value = minimum
    return value


class MemWatchPlugin(BasePlugin):
    def __init__(self, ctx, cfg: dict):
        super().__init__(ctx, cfg)
        self._task: asyncio.Task | None = None
        self._store: SampleStore | None = None
        self._cfg: dict = dict(DEFAULT_CONFIG)
        self._sample_count = 0
        self._last_alert_ts = 0.0
        self._tracemalloc_started = False
        self._stop_event = asyncio.Event()
        self._shutdown_recorded = False
        self._trim_lock = asyncio.Lock()

    # ---------- lifecycle ----------

    async def initialize(self):
        """(Re)start everything from current config; safe on hot reload."""
        await self.terminate(stop_only=True)

        cfg = self.plugin_cfg if isinstance(self.plugin_cfg, dict) else {}
        self._cfg = {
            "sample_interval": int(max(_num(cfg, "sample_interval", 30), 30)),
            "enable_tracemalloc": bool(cfg.get("enable_tracemalloc", False)),
            "enable_gc_objects": bool(cfg.get("enable_gc_objects", False)),
            "gc_objects_interval": int(max(_num(cfg, "gc_objects_interval", 1), 1)),
            "max_rows": int(max(_num(cfg, "max_rows", 0), 0)),
            "max_days": int(max(_num(cfg, "max_days", 0), 0)),
            "alert_enabled": bool(cfg.get("alert_enabled", False)),
            "alert_session": str(cfg.get("alert_session", "") or "").strip(),
            "alert_rss_mb": _num(cfg, "alert_rss_mb"),
            "alert_growth_mb_h": _num(cfg, "alert_growth_mb_h"),
            "alert_cooldown_min": int(max(_num(cfg, "alert_cooldown_min", 5), 5)),
        }

        if self._cfg["enable_tracemalloc"] and not self._tracemalloc_started:
            try:
                import tracemalloc

                tracemalloc.start()
                self._tracemalloc_started = True
            except Exception as e:
                logger.warning(f"[{PLUGIN_ID}] tracemalloc.start() failed: {e}")

        data_dir = self.ctx.get_plugin_data_dir()
        if data_dir is None:  # fall back next to the plugin source
            data_dir = Path(__file__).parent / "data"
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._store = SampleStore(data_dir / "samples.db")

        self._shutdown_recorded = False
        await self._record_event("initialized")
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._sample_loop(), name=f"{PLUGIN_ID}-sampler")
        logger.info(
            f"[{PLUGIN_ID}] started: interval={self._cfg['sample_interval']}s, "
            f"tracemalloc={self._cfg['enable_tracemalloc']}, "
            f"gc_objects={self._cfg['enable_gc_objects']}"
        )

    async def terminate(self, stop_only: bool = False):
        """Cancel the sampler and close the DB. Never raises."""
        async with self._trim_lock:
            await self._terminate(stop_only)

    async def _terminate(self, stop_only: bool):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self._stop_event.set()
        if self._store is not None:
            if not self._shutdown_recorded:
                await self._record_event("reload" if stop_only else "terminated")
            try:
                await self._store.close()
            except Exception as e:
                logger.warning(f"[{PLUGIN_ID}] closing store failed: {e}")
            self._store = None

    async def _record_event(self, event: str) -> bool:
        if self._store is None:
            return False
        try:
            sample = await asyncio.to_thread(collect_sample, False)
            await self._store.add_event(event, os.getpid(), sample)
            await self._store.cleanup(self._cfg["max_rows"], self._cfg["max_days"])
            return True
        except Exception as e:
            logger.error(f"[{PLUGIN_ID}] recording lifecycle event {event} failed: {e}")
            return False

    @on.loaded()
    async def on_loaded(self):
        await self._record_event("loaded")

    @on.shutdown()
    async def on_shutdown(self):
        if not self._shutdown_recorded:
            self._shutdown_recorded = await self._record_event("shutdown")

    # ---------- sampling loop ----------

    async def _sample_loop(self):
        interval = self._cfg["sample_interval"]
        while not self._stop_event.is_set():
            try:
                await self.sample_once(store=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[{PLUGIN_ID}] sample failed: {e}")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=interval
                )
                break  # stop event set
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise

    async def sample_once(self, store: bool = True) -> dict:
        """Collect one sample; optionally persist and run housekeeping."""
        assert self._store is not None
        self._sample_count += 1
        do_gc_objects = (
            self._cfg["enable_gc_objects"]
            and self._sample_count % self._cfg["gc_objects_interval"] == 0
        )
        sample = await asyncio.to_thread(collect_sample, do_gc_objects)
        if store:
            await self._store.add_sample(sample)
            # housekeeping: cheap row count check, run cleanup every ~20 samples
            if self._sample_count % 20 == 1:
                deleted = await self._store.cleanup(
                    self._cfg["max_rows"], self._cfg["max_days"]
                )
                if deleted:
                    logger.info(f"[{PLUGIN_ID}] cleaned {deleted} old samples")
            await self._maybe_alert(sample)
        return sample

    # ---------- alerts ----------

    async def _maybe_alert(self, sample: dict):
        cfg = self._cfg
        if not cfg["alert_enabled"] or not cfg["alert_session"]:
            return
        rss = sample.get("rss_mb")
        if rss is None:
            return
        stats = await self._store.stats()
        first_rss = stats.get("first_rss_mb")
        reasons: list[str] = []
        if rss > cfg["alert_rss_mb"]:
            reasons.append(f"RSS {rss:.0f}MB 超过阈值 {cfg['alert_rss_mb']:.0f}MB")
        if first_rss:
            uptime_h = max((sample.get("uptime_s") or 0) / 3600.0, 1e-6)
            growth_rate = (rss - first_rss) / uptime_h
            if growth_rate > cfg["alert_growth_mb_h"]:
                reasons.append(
                    f"增长速率 {growth_rate:.1f}MB/h 超过阈值 {cfg['alert_growth_mb_h']:.1f}MB/h"
                )
        if not reasons:
            return
        now = time.monotonic()
        if now - self._last_alert_ts < cfg["alert_cooldown_min"] * 60:
            return
        self._last_alert_ts = now
        text = "[内存监控] " + "；".join(reasons)
        try:
            await self.ctx.send_message_chain(
                cfg["alert_session"], MessageChain().text(text)
            )
        except Exception as e:
            logger.warning(f"[{PLUGIN_ID}] send alert failed: {e}")

    # ---------- webui page ----------

    @register.page(
        "/dashboard",
        menu=PageMenu(label={"zh": "内存监控", "en": "Memory Watch"},
                      icon="Cpu", order=60),
    )
    def dashboard(self):
        return PluginPage.from_folder("./web")

    @register.api("GET", "/trim")
    async def api_trim_records(self, range: str = "24h"):
        if self._store is None:
            return {"status": "error", "msg": "plugin not initialized"}
        try:
            support = await asyncio.to_thread(trim_support)
            now = int(time.time())
            span = RANGE_PRESETS.get(range, RANGE_PRESETS["24h"])
            records = await self._store.query_trim_records(now - span if span else 0, now)
            return {"status": "ok", **support, "data": records}
        except Exception as exc:
            logger.error(f"[{PLUGIN_ID}] reading trim records failed: {exc}")
            return {"status": "error", "msg": str(exc)}

    @register.api("POST", "/trim")
    async def api_trim(self, payload: dict | None = None):
        if self._trim_lock.locked():
            return {"status": "error", "msg": "memory trim already in progress"}
        async with self._trim_lock:
            if self._store is None:
                return {"status": "error", "msg": "plugin not initialized"}
            # Keep the store alive even if the HTTP client disconnects mid-trim.
            task = asyncio.create_task(self._trim_and_record())
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def _trim_and_record(self):
        record = None
        try:
            record = await asyncio.to_thread(trim_memory)
            logger.info(f"[{PLUGIN_ID}] malloc_trim(0): {json.dumps(record, ensure_ascii=False)}")
            record = await self._store.add_trim_record(record)
            await self._store.cleanup(self._cfg["max_rows"], self._cfg["max_days"])
            return {"status": "ok", "data": record}
        except TrimUnsupported as exc:
            return {"status": "error", "code": "unsupported", "msg": str(exc)}
        except Exception as exc:
            logger.error(f"[{PLUGIN_ID}] memory trim or recording failed: {exc}")
            return {"status": "error", "msg": str(exc), "data": record}

    @register.api("GET", "/samples")
    async def api_samples(self, range: str = "24h"):
        """Sample series within a time range plus summary stats."""
        if self._store is None:
            return {"status": "error", "msg": "plugin not initialized"}
        try:
            span = RANGE_PRESETS.get(range, RANGE_PRESETS["24h"])
            now = int(time.time())
            since = now - span if span > 0 else 0
            rows = await self._store.query(since, now)
            for row in rows:
                # keep payload small: drop raw gc counts from chart series
                row.pop("gc_counts", None)
            stats = await self._store.stats()
            events = await self._store.query_events(since, now)
            return {"status": "ok", "data": rows, "stats": stats,
                    "events": events, "range": range}
        except Exception as e:
            logger.error(f"[{PLUGIN_ID}] api_samples failed: {e}")
            return {"status": "error", "msg": str(e)}

    @register.api("GET", "/current")
    async def api_current(self):
        """Immediate in-memory reading (not persisted).

        ``gc_counts`` is returned as an int array (parsed from the compact
        storage string); None when gc counting data is unavailable.
        """
        try:
            sample = await asyncio.to_thread(collect_sample, False)
            sample["gc_counts"] = parse_gc_counts(sample.get("gc_counts"))
            return {"status": "ok", "data": sample}
        except Exception as e:
            logger.error(f"[{PLUGIN_ID}] api_current failed: {e}")
            return {"status": "error", "msg": str(e)}

    @register.api("POST", "/sample-now")
    async def api_sample_now(self, payload: dict | None = None):
        """Sample immediately and persist one row."""
        if self._store is None:
            return {"status": "error", "msg": "plugin not initialized"}
        try:
            sample = await self.sample_once(store=True)
            return {"status": "ok", "data": sample}
        except Exception as e:
            logger.error(f"[{PLUGIN_ID}] sample-now failed: {e}")
            return {"status": "error", "msg": str(e)}

    @register.api("GET", "/gc_detail")
    async def api_gc_detail(self):
        """Latest gc_counts (int array) / gc_objects from the newest row with data.

        ``threads`` is None when the table is empty — always safe to consume.
        """
        if self._store is None:
            return {"status": "error", "msg": "plugin not initialized"}
        try:
            rows = await self._store.query(0, int(time.time()) + 60, limit=5000)
            gc_counts = None
            gc_objects = None
            for row in reversed(rows):
                if gc_counts is None and row.get("gc_counts"):
                    gc_counts = row["gc_counts"]
                if gc_objects is None and row.get("gc_objects") is not None:
                    gc_objects = row["gc_objects"]
                if gc_counts is not None and gc_objects is not None:
                    break
            counts = parse_gc_counts(gc_counts)
            return {"status": "ok", "data": {
                "gc_counts": counts, "gc_objects": gc_objects,
                "threads": rows[-1].get("threads") if rows else None,
            }}
        except Exception as e:
            logger.error(f"[{PLUGIN_ID}] api_gc_detail failed: {e}")
            return {"status": "error", "msg": str(e)}
