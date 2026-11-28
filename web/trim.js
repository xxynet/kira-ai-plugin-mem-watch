/* Manual allocator trimming and persistent measurements in both page locales. */
(function () {
    "use strict";
    var messages = {
        zh: {
            title: "手动释放空闲内存", button: "执行 malloc_trim(0)", busy: "正在执行…",
            hint: "仅支持 Linux/glibc；不执行 GC。显示所选时间范围内最近 1000 条记录。减少量为前后观测差值，并发任务可能影响结果。",
            checking: "正在检测支持情况…", supported: "当前进程支持 malloc_trim(0)。",
            linux_glibc_required: "当前系统不支持：需要 Linux/glibc，Windows 不支持。",
            glibc_symbols_unavailable: "当前进程未提供所需的 glibc 接口，无法执行。",
            empty: "当前时间范围内暂无释放记录。", time: "时间 / PID", rss: "RSS 前 → 后",
            uss: "USS 前 → 后", change: "观测减少量", result: "执行结果 / 耗时",
            released: "减少 {value} MiB", increased: "增加 {value} MiB", unavailable: "不可用",
            returned: "已归还空闲页", unchanged: "未归还空闲页",
            error: "操作失败：{error}", load_error: "读取释放记录失败：{error}",
        },
        en: {
            title: "Release unused memory", button: "Run malloc_trim(0)", busy: "Running…",
            hint: "Linux/glibc only; does not run GC. Latest 1000 records in the selected range. Reductions are observed differences and may be affected by concurrent tasks.",
            checking: "Checking support…", supported: "This process supports malloc_trim(0).",
            linux_glibc_required: "Unsupported system: Linux/glibc is required; Windows is not supported.",
            glibc_symbols_unavailable: "This process does not expose the required glibc interfaces.",
            empty: "No release records in the selected range.", time: "Time / PID", rss: "RSS before → after",
            uss: "USS before → after", change: "Observed reduction", result: "Result / duration",
            released: "Reduced {value} MiB", increased: "Increased {value} MiB", unavailable: "Unavailable",
            returned: "Free pages returned", unchanged: "No free pages returned",
            error: "Operation failed: {error}", load_error: "Failed to read release records: {error}",
        },
    };
    var locale = "zh", api, refreshPage, supported = false, reason = "checking", busy = false;
    var rows = [], actionError = "", loadError = "";
    function text(key) { return messages[locale][key] || key; }
    function mb(value) { return value == null ? text("unavailable") : value.toFixed(2) + " MiB"; }
    function change(value) {
        return value == null ? text("unavailable") :
            text(value < 0 ? "increased" : "released").replace("{value}", Math.abs(value).toFixed(2));
    }
    function render() {
        document.querySelectorAll("#trim-panel [data-trim-i18n]").forEach(function (el) {
            el.textContent = text(el.dataset.trimI18n);
        });
        var button = document.getElementById("btn-trim");
        button.disabled = busy || !supported;
        button.textContent = text(busy ? "busy" : "button");
        document.getElementById("trim-support").textContent = text(supported ? "supported" : reason);
        var error = document.getElementById("trim-error");
        error.textContent = [actionError && text("error").replace("{error}", function () { return actionError; }),
            loadError && text("load_error").replace("{error}", function () { return loadError; })].filter(Boolean).join("\n");
        error.hidden = !error.textContent;
        var body = document.getElementById("trim-body");
        body.replaceChildren();
        document.getElementById("trim-empty").hidden = rows.length > 0;
        document.getElementById("trim-table-wrap").hidden = rows.length === 0;
        rows.forEach(function (row) {
            var tr = document.createElement("tr");
            var values = [new Date(row.ts * 1000).toLocaleString(locale === "zh" ? "zh-CN" : "en-US") + " / " + row.pid,
                mb(row.before_rss_mb) + " → " + mb(row.after_rss_mb),
                mb(row.before_uss_mb) + " → " + mb(row.after_uss_mb),
                "RSS: " + change(row.rss_released_mb) + " · USS: " + change(row.uss_released_mb),
                text(row.trim_result ? "returned" : "unchanged") + " / " + row.duration_ms.toFixed(2) + " ms"];
            values.forEach(function (value) {
                var td = document.createElement("td");
                td.textContent = value;
                tr.appendChild(td);
            });
            body.appendChild(tr);
        });
    }
    function failed(response) {
        if (!response || response.status !== "ok") throw new Error(response && response.msg || "invalid response");
        return response;
    }
    function load(range) {
        return Promise.resolve().then(function () { return api.get("trim", { range: range }); })
            .then(failed).then(function (response) {
                supported = response.supported;
                reason = response.reason;
                rows = response.data;
                loadError = "";
                render();
            }).catch(function (error) {
                loadError = String(error.message || error);
                console.error(error);
                render();
            });
    }
    function run() {
        if (busy || !supported) return Promise.resolve();
        busy = true;
        actionError = "";
        render();
        return Promise.resolve().then(function () { return api.post("trim", {}); }).then(function (response) {
            // Preserve the measured result even if persisting it failed.
            if (response && response.data) {
                rows.unshift(response.data);
                render();
            }
            if (response && response.code === "unsupported") {
                supported = false;
                reason = response.msg;
            }
            failed(response);
            return refreshPage();
        }).catch(function (error) {
            actionError = String(error.message || error);
            console.error(error);
        }).finally(function () { busy = false; render(); });
    }
    function init(client, refresh) {
        api = client;
        refreshPage = refresh;
        document.getElementById("btn-trim").addEventListener("click", run);
        render();
    }
    function setLocale(value) { locale = value === "en" ? "en" : "zh"; render(); }
    window.MemWatchTrim = { init: init, load: load, setLocale: setLocale };
})();
