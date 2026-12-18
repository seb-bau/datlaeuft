const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/app.js"), "utf8");

class Element {
  constructor() { this.dataset = {}; this.children = []; this.listeners = {}; this.textContent = ""; }
  appendChild(child) { this.children.push(child); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, handler) { this.listeners[name] = handler; }
}

function storage(values = new Map()) {
  return {get length() { return values.size; }, key: index => [...values.keys()][index],
    getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key), values};
}

function fixture({saved = storage(), search = "?creator=all&craftsman=user%3A1", stateKey = "commission-list-1", optIn = true, address = false, infoEmpty} = {}) {
  const table = new Element();
  if (infoEmpty) table.dataset.infoEmpty = infoEmpty;
  if (optIn) table.dataset.stateKey = stateKey;
  const head = new Element();
  const titles = ["Nummer", "Titel", "Bearbeitungsstand", ""].map(text => Object.assign(new Element(), {textContent: text}));
  if (address) {
    titles[1].textContent = "Adresse";
    titles[1].dataset.filter = "address";
  }
  head.rows = [{cells: titles}];
  table.tHead = head;
  const reset = new Element();
  reset.dataset.resetTableState = stateKey;
  let instance;
  vm.runInNewContext(source, {
    document: {addEventListener: (name, handler) => handler(), createElement: () => new Element(),
      querySelectorAll: selector => selector === "table.datatable" ? [table] : [reset]},
    window: {location: {pathname: "/admin/commissions", search}, sessionStorage: saved},
    DataTable: class {
      constructor(element, options) {
        this.options = options;
        this.loaded = options.stateLoadCallback?.() || null;
        if (this.loaded) options.stateLoadParams?.({}, this.loaded);
        this.columns = titles.map((title, index) => {
          let value = this.loaded?.columns?.[index]?.search?.search || "";
          return {search(next) { if (next === undefined) return value; value = next; return this; }, draw() { return this; }};
        });
        instance = this;
      }
      column(index) { return this.columns[index]; }
    }
  });
  const inputs = head.children[0].children.filter(cell => cell.children.length).map(cell => cell.children[0]);
  return {instance, reset, inputs, saved};
}

test("the address filter compares the full house number independently of the postcode", () => {
  const {inputs, instance} = fixture({address: true, optIn: false});
  function search(value) {
    inputs[1].value = value;
    inputs[1].listeners.input();
    return instance.column(1).search();
  }
  const matches = search("Veilchenweg 4");
  assert.ok(matches("Veilchenweg 4, 44534 Lünen"));
  assert.ok(matches("Veilchenweg 4"));
  for (const number of ["1", "14", "40", "4a", "4 B", "2 - 4", "4-6", "4 / 8"]) {
    assert.equal(matches("Veilchenweg " + number + ", 44534 Lünen"), false, number);
  }
  assert.equal(matches("Veilchenweg, 44534 Lünen"), false);
  assert.equal(matches("Rosenweg 4, 44534 Lünen"), false);
  assert.equal(matches(""), false);
  assert.equal(search('"Veilchenweg 4"')("Veilchenweg 40, 44534 Lünen"), false);
  assert.ok(search("„Veilchenweg 4“")("Veilchenweg 4, 44534 Lünen"));
  assert.ok(search("4 veilchen")("Veilchenweg 004, 44534 Lünen"));
  assert.ok(search("Veilchen   4a")("Veilchenweg 4 A, 44534 Lünen"));
  assert.ok(search("Veilchenweg 4-6")("Veilchenweg 4 – 6, 44534 Lünen"));
  assert.ok(search("Veilchenweg 4 / 8")("Veilchenweg 4/8, 44534 Lünen"));
  assert.ok(search("Veilchenweg 4,44534 Lünen")("Veilchenweg 4, 44534 Lünen"));
  assert.equal(search("Veilchenweg 4, 44536")("Veilchenweg 4, 44534 Lünen"), false);
  assert.equal(search("Veilchenweg"), "Veilchenweg");
  assert.equal(search("44534"), "44534");
  assert.equal(search(""), "");
});

test("the address filter restores the original input and exact match alongside other filters", () => {
  const first = fixture({address: true});
  for (const [index, value] of ["A-123", "Veilchenweg 4"].entries()) {
    first.inputs[index].value = value;
    first.inputs[index].listeners.input();
  }
  const snapshot = {columns: first.instance.columns.map(column => ({search: {search: column.search()}}))};
  first.instance.options.stateSaveParams({}, snapshot);
  first.instance.options.stateSaveCallback({}, snapshot);
  const returned = fixture({address: true, saved: first.saved});
  assert.equal(returned.instance.column(0).search(), "A-123");
  assert.equal(returned.inputs[1].value, "Veilchenweg 4");
  const matches = returned.instance.column(1).search();
  assert.ok(matches("Veilchenweg 4, 44534 Lünen"));
  assert.equal(matches("Veilchenweg 40, 44534 Lünen"), false);
});

test("returning to the same filtered list restores searches, columns, ordering and page", () => {
  const first = fixture();
  const snapshot = {time: Date.now(), start: 25, length: 25, order: [[1, "desc"]], search: {search: "Heizung"},
    columns: [{search: {search: "A-"}}, {search: {search: "Ventil"}}, {search: {search: "Warte auf Annahme"}}, {search: {search: ""}}]};
  first.instance.options.stateSaveCallback({}, snapshot);
  const returned = fixture({saved: first.saved});
  assert.equal(returned.instance.options.stateSave, true);
  assert.equal(returned.instance.options.stateDuration, -1);
  assert.equal(returned.instance.loaded.start, 25);
  assert.equal(returned.instance.loaded.search.search, "Heizung");
  assert.equal(JSON.stringify(returned.instance.loaded.order), JSON.stringify(snapshot.order));
  assert.deepEqual(returned.inputs.map(input => input.value), ["A-", "Ventil", "Warte auf Annahme"]);
  returned.inputs[0].value = "A-123";
  returned.inputs[0].listeners.input();
  assert.equal(returned.instance.column(0).search(), "A-123");
});

test("different filter selections and users keep independent table states", () => {
  const first = fixture();
  first.instance.options.stateSaveCallback({}, {start: 25});
  assert.equal(fixture({saved: first.saved, search: "?creator=all&craftsman=user%3A2"}).instance.loaded, null);
  assert.equal(fixture({saved: first.saved, stateKey: "commission-list-2"}).instance.loaded, null);
  assert.equal(fixture({saved: storage()}).instance.loaded, null);
});

test("type selections and a new column schema use independent saved table states", () => {
  const first = fixture({search: "?commission_type=100", stateKey: "commission-list-1-v3"});
  first.instance.options.stateSaveCallback({}, {start: 25});
  assert.equal(fixture({saved: first.saved, search: "?commission_type=100", stateKey: "commission-list-1-v3"}).instance.loaded.start, 25);
  assert.equal(fixture({saved: first.saved, search: "?commission_type=200", stateKey: "commission-list-1-v3"}).instance.loaded, null);
  assert.equal(fixture({saved: first.saved, search: "?commission_type=100", stateKey: "commission-list-1-v2"}).instance.loaded, null);
});

test("reset clears this order list's saved states and preserves other users and tables", () => {
  const first = fixture();
  first.instance.options.stateSaveCallback({}, {start: 25});
  fixture({saved: first.saved, search: ""}).instance.options.stateSaveCallback({}, {start: 50});
  fixture({saved: first.saved, stateKey: "commission-list-2"}).instance.options.stateSaveCallback({}, {start: 75});
  first.saved.setItem("another-table", "preserve");
  first.reset.listeners.click();
  assert.equal(fixture({saved: first.saved}).instance.loaded, null);
  assert.equal(fixture({saved: first.saved, search: ""}).instance.loaded, null);
  assert.equal(fixture({saved: first.saved, stateKey: "commission-list-2"}).instance.loaded.start, 75);
  assert.equal(first.saved.getItem("another-table"), "preserve");
});

test("unavailable or malformed storage does not prevent filtering", () => {
  const broken = {getItem() { throw new Error("Storage unavailable"); }, setItem() { throw new Error("Storage unavailable"); }, get length() { throw new Error("Storage unavailable"); }};
  const state = fixture({saved: broken});
  assert.equal(state.instance.loaded, null);
  assert.doesNotThrow(() => state.instance.options.stateSaveCallback({}, {start: 0}));
  assert.doesNotThrow(() => state.reset.listeners.click());
  const malformed = storage();
  malformed.setItem("datatable:commission-list-1:/admin/commissions:?creator=all&craftsman=user%3A1", "{");
  assert.equal(fixture({saved: malformed}).instance.loaded, null);
});

test("other tables retain their existing behavior", () => {
  const state = fixture({optIn: false});
  assert.equal(state.instance.options.language.infoEmpty, "Keine Einträge vorhanden");
  assert.equal(state.instance.options.stateSave, undefined);
  assert.equal(state.instance.options.stateLoadCallback, undefined);
  assert.equal(state.reset.listeners.click, undefined);
});

test("the preview footer reports totals and Enter in a column filter does not submit the group form", () => {
  const {instance, inputs} = fixture({optIn: false, infoEmpty: "0 Einträge"});
  const {layout, language} = instance.options;
  assert.equal(layout.bottomStart, "info");
  assert.match(language.info, /_TOTAL_/);
  assert.match(language.infoFiltered, /_MAX_/);
  assert.equal(language.infoEmpty, "0 Einträge");
  inputs[0].form = {};
  const event = {key: "Enter", preventDefault() { this.prevented = true; }, stopPropagation() {}};
  inputs[0].listeners.keydown(event);
  assert.equal(event.prevented, true);
});

function serverFixture({snapshot = null, succeeds = true} = {}) {
  const table = new Element();
  table.dataset = {preferencesUrl: "/admin/invoices/table-state", preferencesView: "invoices", preferencesVersion: "current", savedState: JSON.stringify(snapshot), csrf: "csrf-token"};
  const head = new Element();
  head.rows = [{cells: ["Nummer", "Empfänger", ""].map(text => Object.assign(new Element(), {textContent: text}))}];
  table.tHead = head;
  let notice;
  table.before = element => { notice = element; };
  const reset = new Element();
  reset.dataset.resetPreferences = "invoices";
  const calls = [];
  const timers = new Map();
  const events = {};
  let timerId = 0;
  let instance;
  vm.runInNewContext(source, {
    document: {addEventListener: (name, handler) => handler(), createElement: () => new Element(),
      querySelectorAll: selector => selector === "table.datatable" ? [table] : [reset]},
    window: {addEventListener: (name, handler) => { events[name] = handler; }},
    fetch: async (url, options) => { calls.push({url, options}); return {ok: succeeds}; },
    setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: id => timers.delete(id),
    DataTable: class {
      constructor(element, options) {
        this.options = options;
        this.loaded = options.stateLoadCallback();
        this.columns = head.rows[0].cells.map((cell, index) => {
          let value = this.loaded?.columns?.[index]?.search?.search || "";
          return {search(next) { if (next === undefined) return value; value = next; return this; }, draw() { return this; }};
        });
        instance = this;
      }
      column(index) { return this.columns[index]; }
    }
  });
  return {instance, calls, reset, events, notice, inputs: head.children[0].children.flatMap(cell => cell.children),
    flush() { const pending = [...timers.values()]; timers.clear(); pending.forEach(callback => callback()); }};
}

test("invoice table restores server-backed searches and saves with the session CSRF token", async () => {
  const snapshot = {start: 50, length: 25, search: {search: "Schlüssel"}, columns: [{search: {search: "F-"}}, {search: {search: "Firma"}}, {search: {search: ""}}]};
  const state = serverFixture({snapshot});
  assert.equal(state.instance.options.stateDuration, 0);
  assert.deepEqual(state.inputs.map(input => input.value), ["F-", "Firma"]);
  state.instance.options.stateSaveCallback({}, snapshot);
  assert.equal(state.calls.length, 0);
  state.flush();
  await Promise.resolve();
  assert.equal(state.calls[0].url, "/admin/invoices/table-state");
  assert.equal(state.calls[0].options.headers["X-CSRFToken"], "csrf-token");
  assert.deepEqual(JSON.parse(state.calls[0].options.body), {state: snapshot, version: "current"});
  assert.equal(state.notice.hidden, true);
});

test("invoice table flushes pending state before leaving and reset cancels unsent changes", () => {
  const leaving = serverFixture();
  leaving.instance.options.stateSaveCallback({}, {start: 25});
  leaving.events.pagehide();
  assert.equal(leaving.calls.length, 1);
  assert.equal(leaving.calls[0].options.keepalive, true);
  const resetting = serverFixture();
  resetting.instance.options.stateSaveCallback({}, {start: 25});
  resetting.reset.listeners.click();
  resetting.events.pagehide();
  resetting.flush();
  assert.equal(resetting.calls.length, 0);
});

test("failed preference saves show a German notice while table filtering remains usable", async () => {
  const state = serverFixture({succeeds: false});
  state.instance.options.stateSaveCallback({}, {start: 0});
  state.flush();
  await Promise.resolve();
  assert.equal(state.notice.hidden, false);
  assert.match(state.notice.textContent, /Tabellenfilter konnten nicht gespeichert/);
  state.inputs[0].value = "F-123";
  state.inputs[0].listeners.input();
  assert.equal(state.instance.column(0).search(), "F-123");
});
