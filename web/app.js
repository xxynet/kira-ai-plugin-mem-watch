/* KiraAI Memory Watch — dependency-free frontend.
 *
 * Uses window.PluginPageContext.api (host-provided fetch bridge) when present;
 * falls back to direct /api/plugin/<id>/... calls (JWT cookie) otherwise.
 * Chart is hand-drawn on <canvas> so it works fully offline (no CDN).
 */
(function () {
    "use strict";

    var PLUGIN_ID = "kira-ai-plugin-mem-watch";
    var state = {
        range: "24h",
        rows: [],
        stats: null,
        hovered: null,
    };

    // ---------- API layer ----------

    // Host bridge (plugin-bridge.js) exposes:
    //   window.PluginPageContext.ready() -> Promise<context>  (pluginId/isDark/locale)
    //   window.PluginPageContext.api.get/post/upload/delete/download
    // The api object is NOT on the resolved context. If the bridge is missing
    // (standalone/direct open), fall back to same-origin fetch against
    // /api/plugin/<id>/... (JWT cookie auth handled by the browser).

    var api = null;

    function initApi() {
        function directApi() {
            var base = "/api/plugin/" + PLUGIN_ID + "/";
            return {
                get: function (endpoint, params) {
                    var qs = params ? "?" + new URLSearchParams(params).toString() : "";
                    return fetch(base + endpoint + qs, { credentials: "same-origin" })
                        .then(function (r) { return r.json(); });
                },
                post: function (endpoint, payload) {
                    return fetch(base + endpoint, {
                        method: "POST",
                        credentials: "same-origin",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(payload || {}),
                    }).then(function (r) { return r.json(); });
                },
            };
        }

        if (!window.PluginPageContext || typeof window.PluginPageContext.ready !== "function") {
            return Promise.resolve((api = directApi(), api._fallback = true, api));
        }
        return window.PluginPageContext.ready().then(function () {
            if (window.PluginPageContext.api &&
                typeof window.PluginPageContext.api.get === "function") {
                api = window.PluginPageContext.api;
            } else {
                api = directApi();
                api._fallback = true;
            }
            return api;
        });
    }

    function handleResp(data) {
        if (!data || (data.status !== "ok" && data.status !== "error")) {
            throw new Error((data && data.detail) || "invalid response");
        }
        if (data.status === "error") throw new Error(data.msg || "unknown error");
        return data;
    }

    // ---------- formatting ----------

    function fmtMB(v) { return v == null ? "–" : v.toFixed(1) + " MB"; }

    /* Normalize a gc_counts value to an int array — accepts a comma-joined
     * string (storage form, older /current responses) or an int array (newer
     * backend contract). Returns null for empty/invalid input; never throws.
     * Mirrors backend metrics.parse_gc_counts(). */
    function parseGcCounts(value) {
        if (value == null || value === "") return null;
        try {
            var parts = typeof value === "string" ? value.split(",") : value;
            if (!parts || typeof parts.length !== "number" || parts.length === 0) return null;
            var counts = [];
            for (var i = 0; i < parts.length; i++) {
                var s = String(parts[i]).trim();
                if (s === "") continue;
                if (isNaN(Number(s))) return null;
                counts.push(Number(s));
            }
            return counts.length ? counts : null;
        } catch (e) { return null; }
    }
    function fmtTime(ts) {
        var d = new Date(ts * 1000);
        function p(n) { return (n < 10 ? "0" : "") + n; }
        return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
    }
    function fmtUptime(s) {
        if (s == null) return "–";
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
        return h + " 小时 " + m + " 分钟";
    }

    // ---------- data ----------

    function loadSamples() {
        return api.get("samples", { range: state.range }).then(handleResp).then(function (data) {
            state.rows = data.data || [];
            state.stats = data.stats || null;
            renderStats();
            renderChart();
            window.MemWatchEvents.render(data.events);
        });
    }

    function loadCurrent() {
        return api.get("current").then(handleResp).then(function (data) {
            var d = data.data || {};
            document.getElementById("st-current").textContent = fmtMB(d.rss_mb);
            document.getElementById("st-current-uss").textContent =
                d.uss_mb != null ? "USS " + d.uss_mb.toFixed(1) + " MB" : "USS 不可用";
            document.getElementById("st-uptime").textContent = fmtUptime(d.uptime_s);
            var gcEl = document.getElementById("st-gc");
            var threads = d.threads != null ? d.threads : "?";
            var counts = parseGcCounts(d.gc_counts);
            gcEl.textContent = counts
                ? "线程 " + threads + " · GC 计数 " + counts.join("/")
                : "线程 " + threads + " · GC 计数未启用低频计数";
            document.getElementById("st-tracemalloc").textContent =
                d.python_alloc_mb != null ? "Python 分配 " + d.python_alloc_mb.toFixed(1) + " MB" : "tracemalloc 未开启";
        });
    }

    function renderStats() {
        var s = state.stats || {};
        var first = s.first_rss_mb, peak = s.max_rss_mb;
        document.getElementById("st-baseline").textContent = fmtMB(first);
        document.getElementById("st-baseline-ts").textContent = s.first_ts ? "采样于 " + fmtTime(s.first_ts) : "";
        document.getElementById("st-peak").textContent = fmtMB(peak);
        document.getElementById("st-min").textContent = s.min_rss_mb != null ? "最低 " + s.min_rss_mb.toFixed(1) + " MB" : "";
        var rateEl = document.getElementById("st-rate");
        if (first != null && s.last_ts && s.first_ts && peak != null) {
            var hours = Math.max((s.last_ts - s.first_ts) / 3600, 1e-6);
            var rate = (peak - first) / hours;
            // Rate relative to latest value rather than peak when latest known:
            var lastRow = state.rows.length ? state.rows[state.rows.length - 1] : null;
            if (lastRow && lastRow.rss_mb != null) rate = (lastRow.rss_mb - first) / hours;
            rateEl.textContent = (rate >= 0 ? "+" : "") + rate.toFixed(2) + " MB/h";
            rateEl.className = "value " + (rate > 5 ? "rate-bad" : "rate-ok");
        } else {
            rateEl.textContent = "–";
            rateEl.className = "value";
        }
        document.getElementById("st-count").textContent = s.count != null ? "共 " + s.count + " 个采样点" : "";
    }

    function sampleNow() {
        var btn = document.getElementById("btn-sample");
        btn.disabled = true;
        window.MemWatchFeedback.clear();
        Promise.resolve().then(function () {
            return api.post("sample-now", {});
        }).then(handleResp).then(function () {
            return refresh();
        }).catch(function (e) {
            window.MemWatchFeedback.show(e, "sample_error");
        }).finally(function () { btn.disabled = false; });
    }

    function refresh() {
        window.MemWatchFeedback.clear();
        return Promise.allSettled([loadSamples(), loadCurrent(), window.MemWatchTrim.load(state.range)]).then(function (results) {
            results.forEach(function (result) {
                if (result.status === "rejected") showError(result.reason);
            });
            if (results.every(function (result) { return result.status === "fulfilled"; })) {
                document.getElementById("last-update").textContent =
                    "最后更新 " + new Date().toLocaleTimeString();
            }
        });
    }

    // ---------- chart (hand-drawn canvas, no deps) ----------

    var canvas = null, ctx2d = null, dpr = 1;

    function renderChart() {
        var empty = document.getElementById("chart-empty");
        if (!canvas) {
            canvas = document.getElementById("chart");
            ctx2d = canvas.getContext("2d");
            canvas.addEventListener("mousemove", onHover);
            canvas.addEventListener("mouseleave", function () {
                state.hovered = null;
                document.getElementById("tooltip").hidden = true;
                drawChart();
            });
        }
        empty.hidden = state.rows.length > 0;
        drawChart();
    }

    function niceMax(v) {
        if (v <= 0) return 100;
        var mag = Math.pow(10, Math.floor(Math.log10(v)));
        return Math.ceil(v / (mag / 2)) * (mag / 2);
    }

    function drawChart() {
        var wrap = canvas.parentElement;
        var w = wrap.clientWidth || 800;
        var h = 380;
        dpr = window.devicePixelRatio || 1;
        canvas.width = w * dpr;
        canvas.height = h * dpr;
        canvas.style.width = w + "px";
        canvas.style.height = h + "px";
        ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx2d.clearRect(0, 0, w, h);

        var pad = { l: 52, r: 16, t: 14, b: 28 };
        var plotW = w - pad.l - pad.r, plotH = h - pad.t - pad.b;

        ctx2d.fillStyle = "#8b949e";
        ctx2d.font = "11px system-ui";
        ctx2d.strokeStyle = "#21262d";
        ctx2d.lineWidth = 1;

        var rows = state.rows.filter(function (r) { return r.rss_mb != null; });
        if (rows.length === 0) return;

        var t0 = rows[0].ts, t1 = rows[rows.length - 1].ts || t0 + 1;
        if (t1 === t0) t1 = t0 + 60;
        var maxVal = 0;
        state.rows.forEach(function (r) {
            ["rss_mb", "uss_mb", "python_alloc_mb"].forEach(function (k) {
                if (r[k] != null && r[k] > maxVal) maxVal = r[k];
            });
        });
        maxVal = niceMax(maxVal * 1.1);

        // grid + y labels
        for (var i = 0; i <= 4; i++) {
            var y = pad.t + plotH * i / 4;
            var val = maxVal * (1 - i / 4);
            ctx2d.beginPath();
            ctx2d.moveTo(pad.l, y);
            ctx2d.lineTo(pad.l + plotW, y);
            ctx2d.stroke();
            ctx2d.fillStyle = "#8b949e";
            ctx2d.fillText(val.toFixed(0), 6, y + 4);
        }
        // x labels
        var nx = 5;
        for (var j = 0; j <= nx; j++) {
            var ts = t0 + (t1 - t0) * j / nx;
            var x = pad.l + plotW * j / nx;
            ctx2d.fillText(fmtTime(ts), Math.min(x - 20, w - 48), h - 8);
        }

        function toXY(r) {
            return {
                x: pad.l + plotW * (r.ts - t0) / (t1 - t0),
                y: pad.t + plotH * (1 - r.rss_mb / maxVal),
            };
        }

        function drawSeries(key, color) {
            var pts = state.rows.filter(function (r) { return r[key] != null; });
            if (pts.length === 0) return;
            ctx2d.strokeStyle = color;
            ctx2d.lineWidth = 1.8;
            ctx2d.beginPath();
            var started = false;
            pts.forEach(function (r) {
                var x = pad.l + plotW * (r.ts - t0) / (t1 - t0);
                var y = pad.t + plotH * (1 - r[key] / maxVal);
                if (!started) { ctx2d.moveTo(x, y); started = true; }
                else ctx2d.lineTo(x, y);
            });
            ctx2d.stroke();
        }

        drawSeries("rss_mb", "#58a6ff");
        drawSeries("uss_mb", "#3fb950");
        drawSeries("python_alloc_mb", "#d29922");

        // hover crosshair + point
        if (state.hovered) {
            var p = toXY(state.hovered);
            ctx2d.strokeStyle = "rgba(139,148,158,.4)";
            ctx2d.setLineDash([4, 4]);
            ctx2d.beginPath();
            ctx2d.moveTo(p.x, pad.t);
            ctx2d.lineTo(p.x, pad.t + plotH);
            ctx2d.stroke();
            ctx2d.setLineDash([]);
            ctx2d.fillStyle = "#58a6ff";
            ctx2d.beginPath();
            ctx2d.arc(p.x, p.y, 4, 0, Math.PI * 2);
            ctx2d.fill();
        }
    }

    function onHover(e) {
        var rect = canvas.getBoundingClientRect();
        var mx = e.clientX - rect.left;
        var pad = { l: 52, r: 16 };
        var plotW = canvas.clientWidth - pad.l - pad.r;
        var rows = state.rows;
        if (rows.length < 2) return;
        var t0 = rows[0].ts, t1 = rows[rows.length - 1].ts;
        if (t1 <= t0) return;
        var frac = Math.min(Math.max((mx - pad.l) / plotW, 0), 1);
        var target = t0 + (t1 - t0) * frac;
        var best = null, bestDist = Infinity;
        rows.forEach(function (r) {
            if (r.rss_mb == null) return;
            var d = Math.abs(r.ts - target);
            if (d < bestDist) { bestDist = d; best = r; }
        });
        if (!best) return;
        state.hovered = best;
        var tip = document.getElementById("tooltip");
        var lines = [fmtTime(best.ts) + "  RSS " + fmtMB(best.rss_mb)];
        if (best.uss_mb != null) lines.push("USS " + best.uss_mb.toFixed(1) + " MB");
        if (best.python_alloc_mb != null) lines.push("Python " + best.python_alloc_mb.toFixed(1) + " MB");
        if (best.threads != null) lines.push("线程 " + best.threads);
        tip.textContent = lines.join("  ·  ");
        tip.hidden = false;
        var x = Math.min(Math.max(pad.l + plotW * (best.ts - t0) / (t1 - t0) + 12, 60), canvas.clientWidth - 260);
        tip.style.left = x + "px";
        tip.style.top = "20px";
        drawChart();
    }

    // ---------- boot ----------

    function boot() {
        document.querySelectorAll("#range-tabs button").forEach(function (b) {
            b.addEventListener("click", function () {
                document.querySelectorAll("#range-tabs button").forEach(function (x) { x.classList.remove("active"); });
                b.classList.add("active");
                state.range = b.dataset.range;
                refresh();
            });
        });
        document.getElementById("btn-sample").addEventListener("click", sampleNow);
        document.getElementById("btn-refresh").addEventListener("click", refresh);
        window.addEventListener("resize", function () { if (canvas) drawChart(); });

        initApi().then(function () {
            window.MemWatchTrim.init(api, refresh);
            var bridge = window.PluginPageContext;
            if (bridge && typeof bridge.getContext === "function") {
                window.MemWatchEvents.setLocale((bridge.getContext() || {}).locale);
                window.MemWatchFeedback.setLocale((bridge.getContext() || {}).locale);
                window.MemWatchTrim.setLocale((bridge.getContext() || {}).locale);
            }
            if (bridge && typeof bridge.onContext === "function") {
                bridge.onContext(function (context) {
                    window.MemWatchEvents.setLocale(context.locale);
                    window.MemWatchFeedback.setLocale(context.locale);
                    window.MemWatchTrim.setLocale(context.locale);
                });
            }
            document.getElementById("api-mode").textContent =
                api._fallback ? "直连 API 模式（宿主 bridge 不可用）" : "";
            setInterval(refresh, 60000);
            return refresh();
        }).catch(showError);
    }

    function showError(e) {
        window.MemWatchFeedback.show(e);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
})();
