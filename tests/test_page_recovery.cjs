const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function setup(api) {
    const nodes = new Map();
    const timers = [];
    const logs = [];
    function element() {
        return {
            textContent: "", hidden: true, disabled: false, style: {}, children: [], handlers: {},
            parentElement: { clientWidth: 900 },
            replaceChildren() { this.children = []; },
            appendChild(child) { this.children.push(child); },
            addEventListener(kind, handler) { this.handlers[kind] = handler; },
            getContext() { return new Proxy({}, { get: () => () => {} }); },
        };
    }
    const document = {
        readyState: "complete",
        getElementById(id) {
            if (!nodes.has(id)) nodes.set(id, element());
            return nodes.get(id);
        },
        createElement: element,
        querySelectorAll: () => [],
    };
    const sandbox = {
        document,
        window: {
            addEventListener() {},
            PluginPageContext: {
                ready: () => Promise.resolve({ locale: "en" }),
                getContext: () => ({ locale: "en" }),
                api,
            },
        },
        console: { error: error => logs.push(error) },
        setInterval: callback => timers.push(callback),
        URLSearchParams,
    };
    for (const name of ["events.js", "feedback.js", "trim.js", "app.js"]) {
        vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../web", name), "utf8"), sandbox);
    }
    return { document, timers, logs };
}

const flush = () => new Promise(setImmediate);
const current = { status: "ok", data: { rss_mb: 120, uptime_s: 3600, threads: 4 } };
const legacySamples = { status: "ok", data: [], stats: { count: 0 } };

test("a partial request failure preserves other cards and automatic refresh recovers", async () => {
    let failing = true;
    const failure = new Error("samples unavailable: complete upstream error");
    const { document, timers, logs } = setup({
        get(endpoint) {
            if (endpoint === "trim") return Promise.resolve({ status: "ok", supported: false, reason: "linux_glibc_required", data: [] });
            if (endpoint === "current") return Promise.resolve(current);
            return failing ? Promise.reject(failure) : Promise.resolve(legacySamples);
        },
    });
    await flush();
    assert.equal(document.getElementById("st-current").textContent, "120.0 MB");
    assert.equal(document.getElementById("boot-error").hidden, false);
    assert.equal(document.getElementById("boot-error").textContent, "Loading failed: " + failure.message);
    assert.equal(logs[0], failure);
    assert.equal(timers.length, 1);
    failing = false;
    await timers[0]();
    assert.equal(document.getElementById("boot-error").hidden, true);
    assert.equal(document.getElementById("events-empty").hidden, false);
    assert.equal(document.getElementById("st-count").textContent, "共 0 个采样点");
    assert.ok(document.getElementById("last-update").textContent);
});

test("legacy samples load without errors and manual sampling failures remain inline", async () => {
    const { document, logs } = setup({
        get: endpoint => Promise.resolve(endpoint === "current" ? current :
            endpoint === "trim" ? { status: "ok", supported: false, reason: "linux_glibc_required", data: [] } : legacySamples),
        post: () => Promise.reject(new Error("write failed: full details $&")),
    });
    await flush();
    assert.equal(document.getElementById("boot-error").hidden, true);
    assert.equal(logs.length, 0);
    const button = document.getElementById("btn-sample");
    button.handlers.click();
    await flush();
    assert.equal(button.disabled, false);
    assert.equal(document.getElementById("boot-error").textContent, "Sampling failed: write failed: full details $&");
    assert.equal(document.getElementById("st-current").textContent, "120.0 MB");
});
