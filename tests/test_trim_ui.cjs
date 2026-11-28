const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function setup(api, locale = "en") {
    const nodes = new Map();
    function element() {
        return { textContent: "", hidden: true, disabled: false, children: [], handlers: {},
            replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); },
            addEventListener(kind, handler) { this.handlers[kind] = handler; } };
    }
    const document = {
        getElementById(id) { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
        createElement: element, querySelectorAll: () => [],
    };
    const sandbox = { document, window: {}, console: { error() {} } };
    const source = fs.readFileSync(path.resolve(__dirname, "../web/trim.js"), "utf8");
    vm.runInNewContext(source.replace('var locale = "zh"', 'window.testMessages = messages; var locale = "zh"'), sandbox);
    const trim = sandbox.window.MemWatchTrim;
    trim.init(api, () => trim.load("all"));
    trim.setLocale(locale);
    return { document, trim, messages: sandbox.window.testMessages };
}

const row = { id: 1, ts: 1700000000, pid: 42, before_rss_mb: 120, after_rss_mb: 100,
    before_uss_mb: 80, after_uss_mb: 85, rss_released_mb: 20, uss_released_mb: -5,
    trim_result: 1, duration_ms: 0.25 };
const flush = () => new Promise(setImmediate);

test("unsupported platforms disable the button and translate the explanation", async () => {
    let posts = 0;
    const { document, trim, messages } = setup({
        get: () => Promise.resolve({ status: "ok", supported: false, reason: "linux_glibc_required", data: [] }),
        post() { posts++; },
    });
    await trim.load("24h");
    const button = document.getElementById("btn-trim");
    assert.equal(button.disabled, true);
    assert.match(document.getElementById("trim-support").textContent, /Windows/);
    await button.handlers.click();
    assert.equal(posts, 0);
    trim.setLocale("zh");
    assert.match(document.getElementById("trim-support").textContent, /不支持/);
    assert.deepEqual(Object.keys(messages.zh).sort(), Object.keys(messages.en).sort());
    for (const key of Object.keys(messages.zh)) {
        assert.deepEqual(messages.zh[key].match(/\{\w+\}/g), messages.en[key].match(/\{\w+\}/g));
    }
});

test("manual execution prevents duplicate clicks and displays signed results after refresh", async () => {
    let records = [], finish, posts = 0;
    const { document, trim } = setup({
        get: () => Promise.resolve({ status: "ok", supported: true, data: records }),
        post(endpoint) {
            assert.equal(endpoint, "trim");
            posts++;
            return new Promise(resolve => { finish = () => { records = [row]; resolve({ status: "ok", data: row }); }; });
        },
    });
    await trim.load("all");
    const button = document.getElementById("btn-trim");
    const pending = button.handlers.click();
    await flush();
    assert.equal(button.disabled, true);
    await button.handlers.click();
    assert.equal(posts, 1);
    finish();
    await pending;
    assert.equal(button.disabled, false);
    let cells = document.getElementById("trim-body").children[0].children;
    assert.match(cells[1].textContent, /120.00 MiB → 100.00 MiB/);
    assert.match(cells[3].textContent, /Reduced 20.00 MiB.*Increased 5.00 MiB/);
    trim.setLocale("zh");
    cells = document.getElementById("trim-body").children[0].children;
    assert.match(cells[3].textContent, /减少 20.00 MiB.*增加 5.00 MiB/);
    assert.equal(document.getElementById("trim-error").hidden, true);
});

test("zero-return and missing metrics stay readable; write failures preserve measurements", async () => {
    const measurement = { ...row, trim_result: 0, before_uss_mb: null, after_uss_mb: null,
        uss_released_mb: null, rss_released_mb: 0, after_rss_mb: 120 };
    const { document, trim } = setup({
        get: () => Promise.resolve({ status: "ok", supported: true, data: [] }),
        post: () => Promise.resolve({ status: "error", msg: "disk full $&", data: measurement }),
    });
    await trim.load("all");
    await document.getElementById("btn-trim").handlers.click();
    const cells = document.getElementById("trim-body").children[0].children;
    assert.match(cells[2].textContent, /Unavailable → Unavailable/);
    assert.match(cells[3].textContent, /Reduced 0.00 MiB/);
    assert.match(cells[4].textContent, /No free pages returned/);
    assert.match(document.getElementById("trim-error").textContent, /disk full \$&/);
    assert.equal(document.getElementById("btn-trim").disabled, false);
});

test("request errors recover without erasing previous records", async () => {
    let failing = false;
    const { document, trim } = setup({
        get: () => failing ? Promise.reject(new Error("network unavailable")) :
            Promise.resolve({ status: "ok", supported: true, data: [row] }),
        post: () => Promise.reject(new Error("request failed")),
    });
    await trim.load("all");
    failing = true;
    await trim.load("all");
    assert.equal(document.getElementById("trim-body").children.length, 1);
    assert.match(document.getElementById("trim-error").textContent, /network unavailable/);
    failing = false;
    await trim.load("all");
    assert.equal(document.getElementById("trim-error").hidden, true);
    await document.getElementById("btn-trim").handlers.click();
    assert.match(document.getElementById("trim-error").textContent, /request failed/);
    assert.equal(document.getElementById("btn-trim").disabled, false);
});
