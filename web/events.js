/* Lifecycle event records and translations for the standalone plugin page. */
(function () {
    "use strict";

    var messages = {
        zh: {
            title: "生命周期记录",
            hint: "显示当前时间范围内最近 1000 条事件",
            empty: "当前时间范围内暂无生命周期记录。",
            time: "时间",
            event: "事件",
            pid: "进程 PID",
            rss: "内存 RSS",
            uptime: "进程运行时长",
            initialized: "插件初始化 (initialized)",
            loaded: "系统插件加载完成 (loaded)",
            shutdown: "系统开始关闭 (shutdown)",
            reload: "插件重载 (reload)",
            terminated: "插件停止 (terminated)",
        },
        en: {
            title: "Lifecycle records",
            hint: "Showing the latest 1000 events within the selected time range",
            empty: "No lifecycle records in the selected time range.",
            time: "Time",
            event: "Event",
            pid: "Process PID",
            rss: "Memory RSS",
            uptime: "Process uptime",
            initialized: "Plugin initialized (initialized)",
            loaded: "All plugins loaded (loaded)",
            shutdown: "System shutting down (shutdown)",
            reload: "Plugin reloading (reload)",
            terminated: "Plugin stopped (terminated)",
        },
    };
    var locale = "zh";
    var events = [];

    function render(rows) {
        rows = rows == null ? [] : rows;
        events = rows;
        var body = document.getElementById("events-body");
        body.replaceChildren();
        document.getElementById("events-empty").hidden = rows.length > 0;
        document.getElementById("events-table-wrap").hidden = rows.length === 0;
        rows.forEach(function (event) {
            var tr = document.createElement("tr");
            var values = [
                new Date(event.ts * 1000).toLocaleString(locale === "zh" ? "zh-CN" : "en-US"),
                messages[locale][event.event] || event.event,
                String(event.pid),
                event.rss_mb == null ? "–" : event.rss_mb.toFixed(1) + " MB",
                event.uptime_s == null ? "–" : Math.floor(event.uptime_s / 3600) + ":" +
                    String(Math.floor(event.uptime_s % 3600 / 60)).padStart(2, "0") + ":" +
                    String(Math.floor(event.uptime_s % 60)).padStart(2, "0"),
            ];
            values.forEach(function (value) {
                var td = document.createElement("td");
                td.textContent = value;
                tr.appendChild(td);
            });
            body.appendChild(tr);
        });
    }

    function setLocale(value) {
        locale = value === "en" ? "en" : "zh";
        document.querySelectorAll("#events-panel [data-events-i18n]").forEach(function (el) {
            el.textContent = messages[locale][el.dataset.eventsI18n];
        });
        render(events);
    }

    window.MemWatchEvents = { render: render, setLocale: setLocale };
})();
