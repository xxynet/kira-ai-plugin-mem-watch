const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function loadLocale(locale) {
    return {
        zh: {
            title: "生命周期记录", hint: "显示当前时间范围内最近 1000 条事件",
            empty: "当前时间范围内暂无生命周期记录。", time: "时间", event: "事件",
            pid: "进程 PID", rss: "内存 RSS", uptime: "进程运行时长",
            initialized: "插件初始化 (initialized)", loaded: "系统插件加载完成 (loaded)",
            shutdown: "系统开始关闭 (shutdown)", reload: "插件重载 (reload)",
            terminated: "插件停止 (terminated)",
        },
        en: {
            title: "Lifecycle records", hint: "Showing the latest 1000 events within the selected time range",
            empty: "No lifecycle records in the selected time range.", time: "Time", event: "Event",
            pid: "Process PID", rss: "Memory RSS", uptime: "Process uptime",
            initialized: "Plugin initialized (initialized)", loaded: "All plugins loaded (loaded)",
            shutdown: "System shutting down (shutdown)", reload: "Plugin reloading (reload)",
            terminated: "Plugin stopped (terminated)",
        },
    }[locale];
}

function setup() {
    const nodes = new Map();
    function element() {
        return {
            children: [], textContent: "", hidden: false,
            replaceChildren() { this.children = []; },
            appendChild(child) { this.children.push(child); },
        };
    }
    const headings = Object.keys(loadLocale("zh")).filter(key => !["initialized", "loaded", "shutdown", "reload", "terminated"].includes(key))
        .map(key => Object.assign(element(), { dataset: { eventsI18n: key } }));
    const document = {
        getElementById(id) {
            if (!nodes.has(id)) nodes.set(id, element());
            return nodes.get(id);
        },
        createElement: element,
        querySelectorAll: () => headings,
    };
    const sandbox = { window: {}, document };
    vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../web/events.js"), "utf8"), sandbox);
    return { ui: sandbox.window.MemWatchEvents, document, headings };
}

test("lifecycle rows and headings update in both plugin locales", () => {
    const { ui, document, headings } = setup();
    const zh = loadLocale("zh");
    const en = loadLocale("en");
    assert.deepEqual(Object.keys(zh).sort(), Object.keys(en).sort());
    const kinds = ["initialized", "loaded", "shutdown", "reload", "terminated"];
    const rows = kinds.map(event => ({ ts: 1800000000, event, pid: 123, rss_mb: 128.25, uptime_s: 3661 }));
    ui.render(rows);
    for (const locale of ["zh", "en"]) {
        ui.setLocale(locale);
        const messages = loadLocale(locale);
        headings.forEach(node => assert.equal(node.textContent, messages[node.dataset.eventsI18n]));
        const rendered = document.getElementById("events-body").children;
        assert.equal(rendered.length, 5);
        rendered.forEach((row, index) => {
            assert.equal(row.children[1].textContent, messages[kinds[index]]);
            assert.equal(row.children[2].textContent, "123");
            assert.equal(row.children[3].textContent, "128.3 MB");
            assert.equal(row.children[4].textContent, "1:01:01");
        });
    }
    assert.equal(document.getElementById("events-empty").hidden, true);
    assert.equal(document.getElementById("events-table-wrap").hidden, false);
});

test("empty ranges clear old rows and missing metrics remain readable", () => {
    const { ui, document } = setup();
    ui.render([{ ts: 1800000000, event: "shutdown", pid: 123, rss_mb: null, uptime_s: null }]);
    const row = document.getElementById("events-body").children[0];
    assert.equal(row.children[3].textContent, "–");
    assert.equal(row.children[4].textContent, "–");
    ui.render([]);
    assert.equal(document.getElementById("events-body").children.length, 0);
    assert.equal(document.getElementById("events-empty").hidden, false);
    assert.equal(document.getElementById("events-table-wrap").hidden, true);
});

test("responses without lifecycle events remain usable across locale changes", () => {
    const { ui, document } = setup();
    for (const rows of [undefined, null]) {
        ui.render(rows);
        ui.setLocale("en");
        assert.equal(document.getElementById("events-body").children.length, 0);
        assert.equal(document.getElementById("events-empty").hidden, false);
        assert.equal(document.getElementById("events-table-wrap").hidden, true);
    }
});
