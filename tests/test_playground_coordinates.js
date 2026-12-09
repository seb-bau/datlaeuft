const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/playground_coordinates.js"), "utf8");

class Element {
    constructor() {
        this.listeners = {};
        this.dataset = {};
        this.value = 0;
        this.textContent = "";
        this.disabled = false;
        this.classes = new Set(["d-none"]);
        this.classList = {
            add: value => this.classes.add(value),
            remove: value => this.classes.delete(value),
            contains: value => this.classes.has(value),
        };
    }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    click() { return this.disabled ? Promise.resolve() : this.listeners.click(); }
}

function page(count = 2) {
    const names = ["coordinate-start", "coordinate-stop", "coordinate-progress", "coordinate-status", "coordinate-error", "coordinate-csrf"];
    const elements = Object.fromEntries(names.map(name => [name, new Element()]));
    elements["coordinate-csrf"].value = "csrf-token";
    const rows = Array.from({length: count}, (_, index) => {
        const row = new Element();
        row.dataset = {coordinateUrl: `/playgrounds/${index + 1}/coordinates`, revision: "3"};
        row.result = new Element();
        row.coordinates = new Element();
        row.querySelector = selector => selector === "[data-coordinate-result]" ? row.result : row.coordinates;
        return row;
    });
    const state = {elements, rows, requests: [], respond: async () => ({status: "updated", message: "Position ergänzt", latitude: 51.6, longitude: 7.5})};
    const sandbox = {
        document: {
            getElementById: name => elements[name],
            querySelectorAll: () => rows,
            addEventListener: (name, callback) => callback(),
        },
        AbortController, URLSearchParams, setTimeout, clearTimeout,
        fetch: async (url, options) => {
            state.requests.push({url, options});
            const result = await state.respond(url, options);
            return {ok: result.httpStatus === undefined || result.httpStatus === 200, json: async () => result};
        },
    };
    vm.runInNewContext(source, sandbox);
    state.start = () => elements["coordinate-start"].click();
    state.stop = () => elements["coordinate-stop"].click();
    return state;
}

test("one click processes the full batch sequentially with CSRF and shows each outcome", async () => {
    const state = page(3);
    let active = 0;
    state.respond = async url => {
        assert.equal(++active, 1);
        await Promise.resolve();
        active -= 1;
        return url.includes("/1/")
            ? {status: "updated", message: "Adressposition ermittelt", latitude: 51.6, longitude: 7.5}
            : url.includes("/2/")
                ? {status: "unresolved", message: "Bitte manuell prüfen"}
                : {status: "skipped", message: "Bestehende Position beibehalten"};
    };
    await state.start();
    assert.equal(state.requests.length, 3);
    assert.equal(state.requests[0].options.method, "POST");
    assert.equal(state.requests[0].options.headers["X-CSRFToken"], "csrf-token");
    assert.equal(state.requests[0].options.body.get("revision"), "3");
    assert.equal(state.rows[0].coordinates.textContent, "51.600000 / 7.500000");
    assert.match(state.elements["coordinate-status"].textContent, /1 ergänzt · 1 offen · 1 beibehalten/);
    assert.equal(state.elements["coordinate-progress"].value, 3);
    assert.equal(state.elements["coordinate-start"].disabled, true);
    assert.equal(state.elements["coordinate-stop"].disabled, true);
});

test("pause finishes the current write and resume processes only the remaining rows", async () => {
    const state = page(3);
    let complete;
    state.respond = () => new Promise(resolve => { complete = resolve; });
    const run = state.start();
    await state.start();
    assert.equal(state.requests.length, 1);
    state.stop();
    complete({status: "updated", message: "Gespeichert", latitude: 51.6, longitude: 7.5});
    await run;
    assert.equal(state.requests.length, 1);
    assert.equal(state.elements["coordinate-progress"].value, 1);
    assert.match(state.elements["coordinate-status"].textContent, /angehalten/);
    state.respond = async () => ({status: "skipped", message: "Beibehalten"});
    await state.start();
    assert.deepEqual(state.requests.map(item => item.url), ["/playgrounds/1/coordinates", "/playgrounds/2/coordinates", "/playgrounds/3/coordinates"]);
});

test("provider failures stop further calls and retry the interrupted row without losing completed results", async () => {
    const state = page(3);
    state.respond = async url => url.includes("/1/")
        ? {status: "updated", message: "Gespeichert", latitude: 51.6, longitude: 7.5}
        : {httpStatus: 503, message: "Dienst aktuell nicht verfügbar"};
    await state.start();
    assert.equal(state.requests.length, 2);
    assert.equal(state.elements["coordinate-progress"].value, 1);
    assert.equal(state.elements["coordinate-error"].classList.contains("d-none"), false);
    assert.match(state.elements["coordinate-error"].textContent, /Dienst aktuell nicht verfügbar/);
    state.respond = async () => ({status: "skipped", message: "Beibehalten"});
    await state.start();
    assert.deepEqual(state.requests.map(item => item.url), ["/playgrounds/1/coordinates", "/playgrounds/2/coordinates", "/playgrounds/2/coordinates", "/playgrounds/3/coordinates"]);
    assert.equal(state.elements["coordinate-progress"].value, 3);
});

test("network failures remain retryable and returned messages are inserted as text", async () => {
    const state = page(1);
    state.respond = async () => { throw new Error("Verbindung unterbrochen"); };
    await state.start();
    assert.equal(state.elements["coordinate-progress"].value, 0);
    assert.equal(state.elements["coordinate-start"].disabled, false);
    state.respond = async () => ({status: "unresolved", message: "<script>Kein Treffer</script>"});
    await state.start();
    assert.equal(state.rows[0].result.textContent, "<script>Kein Treffer</script>");
    assert.equal(state.elements["coordinate-progress"].value, 1);
});
