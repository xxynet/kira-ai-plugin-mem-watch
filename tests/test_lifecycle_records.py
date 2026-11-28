"""Regression coverage for persistent lifecycle transitions."""

import asyncio
import os
import sqlite3
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from storage import SampleStore


def test_existing_database_upgrade_and_event_retention(tmp_path):
    db = tmp_path / "samples.db"
    now = int(time.time())
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE samples (ts INTEGER PRIMARY KEY, rss_mb REAL, uss_mb REAL,"
            " python_alloc_mb REAL, threads INTEGER, gc_counts TEXT, gc_objects INTEGER,"
            " gc_time REAL, uptime_s INTEGER, msg_count INTEGER)"
        )
        conn.execute("INSERT INTO samples (ts, rss_mb) VALUES (?, ?)", (now, 123.0))

    async def run():
        store = SampleStore(db)
        try:
            assert (await store.query_events(0, now)) == []
            assert (await store.stats())["first_rss_mb"] == 123.0
            await store.add_event("initialized", 11, {"ts": now - 3 * 86400})
            for event in ("shutdown", "initialized", "loaded"):
                await store.add_event(event, 22, {"ts": now, "rss_mb": 150.0})
            rows = await store.query_events(now, now)
            assert [row["event"] for row in rows] == ["loaded", "initialized", "shutdown"]
            assert len({row["id"] for row in rows}) == 3
            assert [row["event"] for row in await store.query_events(now, now, limit=1)] == ["loaded"]
            assert await store.query_events(now + 1, now + 60) == []
            assert await store.cleanup(max_rows=0, max_days=1) == 1
            assert await store.cleanup(max_rows=2, max_days=0) == 1
            assert [r["event"] for r in await store.query_events(0, now)] == ["loaded", "initialized"]
            assert (await store.stats())["count"] == 1
        finally:
            await store.close()
        reopened = SampleStore(db)
        try:
            assert len(await reopened.query_events(0, now)) == 2
            assert (await reopened.stats())["first_rss_mb"] == 123.0
        finally:
            await reopened.close()

    asyncio.run(run())


def test_reload_and_system_shutdown_are_distinct_and_persistent(tmp_path):
    import main as plugin_main

    async def run():
        ctx = MagicMock()
        ctx.get_plugin_data_dir.return_value = tmp_path
        plugin = plugin_main.MemWatchPlugin(ctx, {})
        await plugin.initialize()
        try:
            await plugin.on_loaded()
            await plugin.initialize()
            await plugin.terminate()
            plugin = plugin_main.MemWatchPlugin(ctx, {})
            await plugin.initialize()
            await plugin.on_shutdown()
            await plugin.on_shutdown()
            response = await plugin.api_samples("all")
            assert response["status"] == "ok"
            assert [e["event"] for e in reversed(response["events"])] == [
                "initialized", "loaded", "reload", "initialized", "terminated",
                "initialized", "shutdown",
            ]
            assert all(e["pid"] == os.getpid() for e in response["events"])
            assert all(e["rss_mb"] > 0 for e in response["events"])
        finally:
            await plugin.terminate()
        await plugin.terminate()
        restarted = plugin_main.MemWatchPlugin(ctx, {})
        await restarted.initialize()
        await restarted.terminate()
        store = SampleStore(tmp_path / "samples.db")
        try:
            rows = await store.query_events(0, int(time.time()) + 60)
            assert [e["event"] for e in reversed(rows)] == [
                "initialized", "loaded", "reload", "initialized", "terminated",
                "initialized", "shutdown",
                "initialized", "terminated",
            ]
        finally:
            await store.close()

    asyncio.run(run())


def test_records_are_served_with_the_dashboard_and_samples_route(tmp_path):
    import httpx
    from fastapi import FastAPI
    import main as plugin_main
    from core.plugin import registry
    from webui.plugin_bindings import PluginWebBindings
    from webui.routes.auth import require_auth

    async def run():
        ctx = MagicMock()
        ctx.get_plugin_data_dir.return_value = tmp_path
        plugin = plugin_main.MemWatchPlugin(ctx, {})
        await plugin.initialize()
        try:
            pid = plugin_main.PLUGIN_ID
            manager = MagicMock()
            manager.get_plugin_components.return_value = registry._plugin_components
            manager.get_plugin_module_path.return_value = Path(plugin_main.__file__).parent
            manager.get_plugin_inst.return_value = plugin
            manager.is_plugin_enabled.return_value = True
            app = FastAPI()
            app.dependency_overrides[require_auth] = lambda: "isolated-test"
            bindings = PluginWebBindings(manager, app)
            page = registry._plugin_components[pid].pages[0]
            route = f"/page/plugin/{pid}/dashboard"
            assert bindings._mount_page(pid, route, "dashboard", bindings._resolve_page(pid, page), False, True)
            bindings.register_apis(pid)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=True) as client:
                response = await client.get(route)
                assert response.status_code == 200
                assert 'id="events-panel"' in response.text
                assert 'id="trim-panel"' in response.text
                assert response.text.index('./events.js') < response.text.index('./app.js')
                assert (await client.get(route + "/events.js")).status_code == 200
                assert (await client.get(route + "/trim.js")).status_code == 200
                response = await client.get(f"/api/plugin/{pid}/samples", params={"range": "all"})
                assert response.status_code == 200
                payload = response.json()
                assert {"data", "stats", "range", "events"} <= payload.keys()
                assert payload["events"][0]["event"] == "initialized"
                hooks = registry._plugin_components[pid].hooks
                assert len([hook for hook in hooks if hook.event_type.name in {"ON_LOADED", "ON_SHUTDOWN"}]) == 2
        finally:
            await plugin.terminate()

    asyncio.run(run())


def test_event_write_error_does_not_prevent_store_close(tmp_path, monkeypatch):
    import main as plugin_main

    async def run():
        ctx = MagicMock()
        ctx.get_plugin_data_dir.return_value = tmp_path
        plugin = plugin_main.MemWatchPlugin(ctx, {})
        await plugin.initialize()
        store = plugin._store
        monkeypatch.setattr(store, "add_event", AsyncMock(side_effect=sqlite3.OperationalError("disk full")))
        log = MagicMock()
        monkeypatch.setattr(plugin_main, "logger", log)
        await plugin.terminate()
        assert plugin._store is None and plugin._task is None
        assert store._conn is None
        assert any("terminated" in str(call) and "disk full" in str(call) for call in log.error.call_args_list)

    asyncio.run(run())
