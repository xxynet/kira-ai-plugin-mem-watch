"""Offline tests for kira-ai-plugin-mem-watch (no KiraAI runtime needed)."""

import asyncio
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from metrics import collect_sample, parse_gc_counts, read_rss_mb, read_uss_mb  # noqa: E402
from storage import SampleStore  # noqa: E402


def test_metrics_never_raise():
    sample = collect_sample(count_objects=True)
    assert sample["rss_mb"] is not None and sample["rss_mb"] > 0
    assert sample["uptime_s"] is not None
    # uss may be None on systems without smaps_rollup — that's fine
    print("sample:", {k: v for k, v in sample.items() if k != "gc_counts"})


def test_store_roundtrip_and_cleanup():
    async def run():
        with tempfile.TemporaryDirectory() as td:
            store = SampleStore(Path(td) / "samples.db")
            base = int(time.time()) - 10 * 86400
            for i in range(50):
                await store.add_sample({"ts": base + i * 60, "rss_mb": 100 + i, "uss_mb": 80.0})
            rows = await store.query(base, base + 10 * 86400)
            assert len(rows) == 50
            stats = await store.stats()
            assert stats["count"] == 50
            assert stats["first_rss_mb"] == 100.0
            assert stats["max_rss_mb"] == 149.0
            deleted = await store.cleanup(max_rows=10, max_days=0)
            rows2 = await store.query(0, int(time.time()) + 60)
            assert len(rows2) == 10
            assert rows2[0]["rss_mb"] == 140.0  # newest kept
            assert deleted >= 0
            deleted = await store.cleanup(max_rows=0, max_days=1)
            rows3 = await store.query(0, int(time.time()) + 60)
            assert len(rows3) == 0
            await store.close()
    asyncio.run(run())


def test_plugin_lifecycle():
    import os
    os.makedirs("data", exist_ok=True)  # core logger writes ./data/log.log
    import main as plugin_main

    async def run():
        with tempfile.TemporaryDirectory() as td:
            ctx = MagicMock()
            ctx.get_plugin_data_dir.return_value = Path(td)
            plugin = plugin_main.MemWatchPlugin(ctx, {"sample_interval": 1, "alert_enabled": False})
            await plugin.initialize()
            assert plugin._task is not None
            sample = await plugin.sample_once(store=True)
            assert sample["rss_mb"] is not None
            rows = await plugin._store.query(0, int(time.time()) + 60)
            assert len(rows) == 1
            # hot reload: initialize again must cancel old task cleanly
            old_task = plugin._task
            await plugin.initialize()
            assert old_task.cancelled() or old_task.done()
            # API endpoints work
            res = await plugin.api_current()
            assert res["status"] == "ok"
            res = await plugin.api_samples("6h")
            assert res["status"] == "ok"
            res = await plugin.api_sample_now({})
            assert res["status"] == "ok"
            res = await plugin.api_gc_detail()
            assert res["status"] == "ok"
            await plugin.terminate()
            assert plugin._task is None
            assert plugin._store is None
    asyncio.run(run())


def test_schema_and_manifest():
    import json
    import os
    os.makedirs("data", exist_ok=True)
    import main as plugin_main
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["plugin_id"] == "kira-ai-plugin-mem-watch"
    assert manifest["core_version"].startswith(">=")
    schema = json.loads((root / "schema.json").read_text(encoding="utf-8"))
    defaults = set(plugin_main.DEFAULT_CONFIG)
    schema_keys = set()
    for section in schema.values():
        schema_keys.update(section["fields"].keys())
    assert defaults == schema_keys, f"mismatch: {defaults ^ schema_keys}"
    # web assets exist
    for name in ("index.html", "style.css", "app.js"):
        assert (root / "web" / name).exists()


def test_parse_gc_counts_contract():
    """gc_counts type contract: storage string <-> int array for APIs/frontend."""
    # storage form (comma-joined string) parses to int list
    assert parse_gc_counts("123,45,7") == [123, 45, 7]
    assert parse_gc_counts("123, 45") == [123, 45]
    # already-array / tuple passthrough
    assert parse_gc_counts([1, 2, 3]) == [1, 2, 3]
    assert parse_gc_counts((4, 5)) == [4, 5]
    # empty / invalid -> None, never raises
    assert parse_gc_counts(None) is None
    assert parse_gc_counts("") is None
    assert parse_gc_counts("a,b") is None
    assert parse_gc_counts([]) is None
    assert parse_gc_counts(42) is None
    # collect_sample keeps the compact storage string (or None)
    sample = collect_sample(count_objects=False)
    assert sample["gc_counts"] is None or isinstance(sample["gc_counts"], str)


def test_api_current_returns_array_gc_counts():
    """/current must expose gc_counts as an int array (frontend .join contract)."""
    import main as plugin_main

    async def run():
        with tempfile.TemporaryDirectory() as td:
            ctx = MagicMock()
            ctx.get_plugin_data_dir.return_value = Path(td)
            plugin = plugin_main.MemWatchPlugin(ctx, {"enable_gc_objects": True,
                                                     "gc_objects_interval": 1})
            await plugin.initialize()
            res = await plugin.api_current()
            assert res["status"] == "ok"
            counts = res["data"]["gc_counts"]
            assert counts is None or (
                isinstance(counts, list)
                and all(isinstance(x, int) for x in counts)
            )
            res2 = await plugin.api_gc_detail()
            assert res2["status"] == "ok"
            data = res2["data"]
            # empty table must stay safe: no list indexing errors
            assert data["gc_counts"] is None or isinstance(data["gc_counts"], list)
            assert data["threads"] is None or isinstance(data["threads"], int)
            await plugin.terminate()
    asyncio.run(run())


def test_web_app_matches_bridge_contract():
    """app.js must use window.PluginPageContext.api (not ctx.api from ready())."""
    root = Path(__file__).resolve().parents[1]
    src = (root / "web" / "app.js").read_text(encoding="utf-8")
    bridge = Path("/app/webui/frontend/public/plugin-bridge.js")
    if bridge.exists():
        bsrc = bridge.read_text(encoding="utf-8")
        # api object lives on window.PluginPageContext, not on the ready() context
        assert "window.PluginPageContext = {" in bsrc
        assert "api: {" in bsrc and "ready: ready," in bsrc
    assert "ctx.api" not in src, "ready() resolves a plain context object without .api"
    assert "window.PluginPageContext.api" in src
    assert "PluginPageContext.ready()" in src
    # gc_counts contract: frontend must tolerate string (storage) or array (API)
    assert "parseGcCounts" in src
    assert ".gc_counts.join" not in src
    # direct fallback exists for missing bridge (offline/standalone)
    assert "/api/plugin/" in src
    # no external CDN dependency
    for cdn in ("http://", "https://cdn", "echarts"):
        assert cdn not in src


if __name__ == "__main__":
    test_metrics_never_raise()
    test_store_roundtrip_and_cleanup()
    test_plugin_lifecycle()
    test_schema_and_manifest()
    print("ALL TESTS PASSED")
