/* Non-blocking feedback for page requests and manual sampling. */
(function () {
    "use strict";

    var messages = {
        zh: {
            load_error: "加载失败：{error}",
            sample_error: "采样失败：{error}",
        },
        en: {
            load_error: "Loading failed: {error}",
            sample_error: "Sampling failed: {error}",
        },
    };
    var locale = "zh";
    var errors = [];

    function render() {
        var el = document.getElementById("boot-error");
        el.textContent = errors.map(function (item) {
            return messages[locale][item.key].replace("{error}", function () { return item.message; });
        }).join("\n");
        el.hidden = errors.length === 0;
    }

    function show(error, key) {
        console.error(error);
        errors.push({ key: key || "load_error", message: String(error && error.message ? error.message : error) });
        render();
    }

    function clear() {
        errors = [];
        render();
    }

    function setLocale(value) {
        locale = value === "en" ? "en" : "zh";
        render();
    }

    window.MemWatchFeedback = { show: show, clear: clear, setLocale: setLocale };
})();
