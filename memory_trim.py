"""Explicit release of free allocator pages on Linux with glibc."""

from __future__ import annotations

import ctypes
import os
import sys
import time

try:
    from .metrics import read_rss_mb, read_uss_mb
except ImportError:
    from metrics import read_rss_mb, read_uss_mb


class TrimUnsupported(RuntimeError):
    """The current process does not expose the required glibc interfaces."""


def _load_trim():
    if sys.platform != "linux":
        raise TrimUnsupported("linux_glibc_required")
    try:
        libc = ctypes.CDLL(None)
        version = libc.gnu_get_libc_version
        version.argtypes = []
        version.restype = ctypes.c_char_p
        if not version():
            raise TrimUnsupported("linux_glibc_required")
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        return trim
    except (AttributeError, OSError) as exc:
        raise TrimUnsupported("glibc_symbols_unavailable") from exc


def trim_support() -> dict:
    try:
        _load_trim()
        return {"supported": True, "reason": None}
    except TrimUnsupported as exc:
        return {"supported": False, "reason": str(exc)}


def trim_memory() -> dict:
    """Measure one malloc_trim(0) call without invoking garbage collection."""
    trim = _load_trim()
    before_rss = read_rss_mb()
    before_uss = read_uss_mb()
    ts = int(time.time())
    started = time.perf_counter()
    result = int(trim(0))
    duration_ms = (time.perf_counter() - started) * 1000
    after_rss = read_rss_mb()
    after_uss = read_uss_mb()
    return {
        "ts": ts, "pid": os.getpid(), "trim_result": result,
        "duration_ms": duration_ms,
        "before_rss_mb": before_rss, "after_rss_mb": after_rss,
        "before_uss_mb": before_uss, "after_uss_mb": after_uss,
        "rss_released_mb": None if before_rss is None or after_rss is None else before_rss - after_rss,
        "uss_released_mb": None if before_uss is None or after_uss is None else before_uss - after_uss,
    }
