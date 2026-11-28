"""Allocator support, signed measurements, persistence and API lifecycle."""

import asyncio
import sqlite3
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import memory_trim
from storage import SampleStore


def result(**overrides):
    return {"ts": int(time.time()), "pid": 42, "trim_result": 1, "duration_ms": 0.5,
            "before_rss_mb": 100.0, "after_rss_mb": 80.0,
            "before_uss_mb": 70.0, "after_uss_mb": 75.0,
            "rss_released_mb": 20.0, "uss_released_mb": -5.0, **overrides}


def test_unsupported_platform_never_loads_native_library(monkeypatch):
    monkeypatch.setattr(memory_trim.sys, "platform", "win32")
    load = MagicMock()
    monkeypatch.setattr(memory_trim.ctypes, "CDLL", load)
    assert memory_trim.trim_support() == {"supported": False, "reason": "linux_glibc_required"}
    with pytest.raises(memory_trim.TrimUnsupported):
        memory_trim.trim_memory()
    load.assert_not_called()


def test_glibc_detection_only_checks_symbols(monkeypatch):
    monkeypatch.setattr(memory_trim.sys, "platform", "linux")
    libc = MagicMock()
    libc.gnu_get_libc_version.return_value = b"2.39"
    monkeypatch.setattr(memory_trim.ctypes, "CDLL", MagicMock(return_value=libc))
    assert memory_trim.trim_support()["supported"] is True
    libc.malloc_trim.assert_not_called()
    assert libc.malloc_trim.argtypes == [memory_trim.ctypes.c_size_t]
    assert libc.malloc_trim.restype is memory_trim.ctypes.c_int
    monkeypatch.setattr(memory_trim.ctypes, "CDLL", MagicMock(return_value=object()))
    assert memory_trim.trim_support() == {"supported": False, "reason": "glibc_symbols_unavailable"}


@pytest.mark.parametrize("native_result", [0, 1])
def test_measurements_preserve_increases_and_missing_metrics(monkeypatch, native_result):
    calls = []
    rss = iter([100.0, 103.0])
    uss = iter([None, None])
    trim = MagicMock(side_effect=lambda pad: calls.append(("trim", pad)) or native_result)
    monkeypatch.setattr(memory_trim, "_load_trim", lambda: trim)
    monkeypatch.setattr(memory_trim, "read_rss_mb", lambda: calls.append("rss") or next(rss))
    monkeypatch.setattr(memory_trim, "read_uss_mb", lambda: calls.append("uss") or next(uss))
    row = memory_trim.trim_memory()
    assert calls == ["rss", "uss", ("trim", 0), "rss", "uss"]
    assert row["rss_released_mb"] == -3.0
    assert row["uss_released_mb"] is None
    assert row["trim_result"] == native_result
    assert row["duration_ms"] >= 0


def test_trim_records_upgrade_persistence_and_retention(tmp_path):
    async def run():
        db = tmp_path / "samples.db"
        # Existing database data must survive the additive table creation.
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,"
                         " event TEXT NOT NULL, pid INTEGER NOT NULL, rss_mb REAL, uptime_s INTEGER)")
            conn.execute("INSERT INTO events (ts,event,pid) VALUES (?, 'initialized', 1)", (int(time.time()),))
        store = SampleStore(db)
        old = result(ts=int(time.time()) - 3 * 86400)
        await store.add_trim_record(old)
        first = await store.add_trim_record(result())
        second = await store.add_trim_record(result(trim_result=0))
        await store.close()
        store = SampleStore(db)
        try:
            rows = await store.query_trim_records(0, int(time.time()) + 60)
            assert [r["id"] for r in rows[:2]] == [second["id"], first["id"]]
            assert rows[1]["uss_released_mb"] == -5.0
            assert await store.query_trim_records(old["ts"], old["ts"]) == [{"id": 1, **old}]
            assert await store.cleanup(0, 1) == 1
            assert await store.cleanup(1, 0) == 1
            assert (await store.query_trim_records(0, int(time.time()) + 60))[0]["id"] == second["id"]
            assert len(await store.query_events(0, int(time.time()) + 60)) == 1
        finally:
            await store.close()
    asyncio.run(run())


def test_trim_api_persists_rejects_overlap_and_waits_before_close(tmp_path, monkeypatch):
    import main as plugin_main

    async def run():
        plugin = plugin_main.MemWatchPlugin(MagicMock(), {})
        plugin._store = SampleStore(tmp_path / "samples.db")
        entered = threading.Event()
        release = threading.Event()
        def trim():
            entered.set()
            assert release.wait(5)
            return result()
        monkeypatch.setattr(plugin_main, "trim_memory", trim)
        task = asyncio.create_task(plugin.api_trim())
        assert await asyncio.to_thread(entered.wait, 5)
        assert (await plugin.api_trim())["status"] == "error"
        stopping = asyncio.create_task(plugin.terminate())
        await asyncio.sleep(0)
        assert not stopping.done()
        # A cancelled request must still persist its completed native operation.
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await stopping
        assert plugin._store is None
        store = SampleStore(tmp_path / "samples.db")
        try:
            assert len(await store.query_trim_records(0, int(time.time()) + 60)) == 1
        finally:
            await store.close()
    asyncio.run(run())


def test_trim_http_routes_and_unsupported_behavior(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    import main as plugin_main
    from core.plugin import registry
    from webui.plugin_bindings import PluginWebBindings
    from webui.routes.auth import require_auth

    async def run():
        plugin = plugin_main.MemWatchPlugin(MagicMock(), {})
        plugin._store = SampleStore(tmp_path / "samples.db")
        manager = MagicMock()
        manager.get_plugin_components.return_value = registry._plugin_components
        manager.get_plugin_inst.return_value = plugin
        manager.is_plugin_enabled.return_value = True
        app = FastAPI()
        app.dependency_overrides[require_auth] = lambda: "isolated-test"
        PluginWebBindings(manager, app).register_apis(plugin_main.PLUGIN_ID)
        monkeypatch.setattr(plugin_main, "trim_support", lambda: {"supported": True, "reason": None})
        monkeypatch.setattr(plugin_main, "trim_memory", lambda: result())
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = f"/api/plugin/{plugin_main.PLUGIN_ID}/trim"
                response = (await client.post(url, json={})).json()
                assert response["status"] == "ok" and response["data"]["rss_released_mb"] == 20
                response = (await client.get(url, params={"range": "all"})).json()
                assert response["supported"] and len(response["data"]) == 1
                def unsupported():
                    raise memory_trim.TrimUnsupported("linux_glibc_required")
                monkeypatch.setattr(plugin_main, "trim_memory", unsupported)
                response = (await client.post(url, json={})).json()
                assert response["code"] == "unsupported"
                assert len((await client.get(url)).json()["data"]) == 1
        finally:
            await plugin.terminate()
    asyncio.run(run())


def test_trim_write_failure_returns_measurement_without_repeating_native_call(tmp_path, monkeypatch):
    import main as plugin_main

    async def run():
        plugin = plugin_main.MemWatchPlugin(MagicMock(), {})
        trim = MagicMock(return_value=result())
        monkeypatch.setattr(plugin_main, "trim_memory", trim)
        assert (await plugin.api_trim())["status"] == "error"
        trim.assert_not_called()
        plugin._store = SampleStore(tmp_path / "samples.db")
        monkeypatch.setattr(plugin._store, "add_trim_record", AsyncMock(side_effect=sqlite3.OperationalError("disk full")))
        response = await plugin.api_trim()
        assert response["status"] == "error" and response["msg"] == "disk full"
        assert response["data"]["rss_released_mb"] == 20.0
        assert trim.call_count == 1
        await plugin.terminate()
    asyncio.run(run())
