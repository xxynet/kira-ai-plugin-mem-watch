"""Low-overhead process memory metric collection (Linux-first, best effort)."""

from __future__ import annotations

import gc
import os
import time

PAGE_SIZE = 4096


def parse_gc_counts(value) -> list[int] | None:
    """Normalize a gc_counts value (comma-joined string or list) to an int list.

    Shared by backend API responses and mirrored by the frontend (web/app.js
    ``parseGcCounts``): returns None for empty/invalid input, never raises.
    """
    if value is None or value == "":
        return None
    try:
        if isinstance(value, str):
            parts = value.split(",")
        elif isinstance(value, (list, tuple)):
            parts = list(value)
        else:
            return None
        counts = [int(str(x).strip()) for x in parts if str(x).strip() != ""]
        return counts or None
    except (ValueError, TypeError):
        return None


def _read_status() -> dict[str, int]:
    """Parse /proc/self/status VmRSS / VmSize etc. (kB fields)."""
    result: dict[str, int] = {}
    try:
        with open("/proc/self/status", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Vm"):
                    key, _, rest = line.partition(":")
                    value = rest.strip().split()[0]
                    result[key] = int(value)  # kB
    except OSError:
        pass
    return result


def read_rss_mb() -> float | None:
    """RSS in MB. Prefer /proc VmRSS, fall back to psutil, then resource."""
    status = _read_status()
    if "VmRSS" in status:
        return status["VmRSS"] / 1024.0
    try:
        import psutil  # type: ignore

        return psutil.Process().memory_info().rss / (1024 * 1024)
    except Exception:
        pass
    try:
        import resource

        # ru_maxrss is high-water mark, only a rough fallback
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:
        return None


def read_uss_mb() -> float | None:
    """USS in MB from smaps_rollup (Private_Clean + Private_Dirty), or None."""
    try:
        private_kb = 0
        with open("/proc/self/smaps_rollup", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Private_Clean:") or line.startswith("Private_Dirty:"):
                    private_kb += int(line.split()[1])
        if private_kb > 0:
            return private_kb / 1024.0
    except (OSError, ValueError):
        pass
    try:
        import psutil  # type: ignore

        proc = psutil.Process()
        if hasattr(proc, "memory_full_info"):
            return proc.memory_full_info().uss / (1024 * 1024)
    except Exception:
        pass
    return None


def read_python_alloc_mb() -> float | None:
    """tracemalloc traced size in MB if tracing is active, else None."""
    try:
        import tracemalloc

        if tracemalloc.is_tracing():
            current, _peak = tracemalloc.get_traced_memory()
            return current / (1024 * 1024)
    except Exception:
        pass
    return None


def read_thread_count() -> int:
    try:
        import threading

        return threading.active_count()
    except Exception:
        return 0


def read_gc_stats(count_objects: bool) -> tuple[str | None, int | None, float | None]:
    """Return (gc_counts_json, gc_object_total, gc_time_seconds).

    ``gc_counts_json`` is a comma-joined string (compact storage form for the
    SQLite row); API responses should convert it to an int list — see
    ``parse_gc_counts``. ``count_objects`` walks all objects and is expensive —
    sample it rarely.
    """
    try:
        counts = gc.get_count()
        counts_json = ",".join(str(c) for c in counts)
        gc_time = getattr(gc, "get_stats", None)
        total_time = 0.0
        if gc_time:
            for gen in gc.get_stats():
                total_time += gen.get("gc_time", 0) / 1000.0  # microseconds -> s
        obj_total: int | None = None
        if count_objects:
            obj_total = len(gc.get_objects())
        return counts_json, obj_total, total_time or None
    except Exception:
        return None, None, None


def read_message_count() -> int | None:
    """Best-effort reuse of host-provided message statistics; None when absent."""
    try:
        from core import statistics as core_statistics  # type: ignore

        for name in ("get_total_messages", "total_messages", "message_count"):
            attr = getattr(core_statistics, name, None)
            if callable(attr):
                value = attr()
                if isinstance(value, (int, float)):
                    return int(value)
            elif isinstance(attr, (int, float)):
                return int(attr)
    except Exception:
        pass
    return None


def collect_sample(count_objects: bool = False) -> dict:
    """Collect one sample dict. Never raises; missing metrics stay None."""
    sample: dict = {
        "ts": int(time.time()),
        "rss_mb": None,
        "uss_mb": None,
        "python_alloc_mb": None,
        "threads": None,
        "gc_counts": None,
        "gc_objects": None,
        "gc_time": None,
        "uptime_s": None,
        "msg_count": None,
    }
    try:
        sample["rss_mb"] = read_rss_mb()
    except Exception:
        pass
    try:
        sample["uss_mb"] = read_uss_mb()
    except Exception:
        pass
    try:
        sample["python_alloc_mb"] = read_python_alloc_mb()
    except Exception:
        pass
    try:
        sample["threads"] = read_thread_count()
    except Exception:
        pass
    try:
        counts_json, obj_total, gc_time = read_gc_stats(count_objects)
        sample["gc_counts"] = counts_json
        sample["gc_objects"] = obj_total
        sample["gc_time"] = gc_time
    except Exception:
        pass
    try:
        sample["uptime_s"] = int(time.time() - _process_start_time())
    except Exception:
        pass
    try:
        sample["msg_count"] = read_message_count()
    except Exception:
        pass
    return sample


_PROC_START_CACHE: float | None = None


def _process_start_time() -> float:
    global _PROC_START_CACHE
    if _PROC_START_CACHE is None:
        try:
            btime = None
            with open("/proc/stat", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("btime"):
                        btime = float(line.split()[1])
                        break
            if btime is not None:
                with open("/proc/self/stat", encoding="utf-8", errors="replace") as f:
                    fields = f.read().rsplit(")", 1)[-1].split()
                starttime_ticks = float(fields[19])  # field 22 overall, offset after ")"
                clk = os.sysconf("SC_CLK_TCK")
                _PROC_START_CACHE = btime + starttime_ticks / clk
            else:
                _PROC_START_CACHE = time.time()
        except Exception:
            _PROC_START_CACHE = time.time()
    return _PROC_START_CACHE
