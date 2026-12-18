const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/table_export.js"), "utf8");

function row(...values) {
  return {cells: values.map(textContent => ({textContent}))};
}

function fixture({header, visible, filtered, failExcel = false}) {
  const body = {rows: visible};
  const table = {tHead: {rows: [header, row("Filter", "Filter")]}, tBodies: [body]};
  const toggle = {querySelector: () => ({})};
  const error = {hidden: true};
  const actions = {};
  const downloads = [];
  const sheet = {
    columns: header.cells.filter(cell => cell.dataset?.export !== "false").map(() => ({})),
    addRows(rows) { this.rows = rows.map(values => [...values]); },
    getRow: () => ({})
  };
  const menu = {
    dataset: {exportTable: "table", filename: "liste", sheet: "Übersicht"},
    querySelector: selector => selector === ".dropdown-toggle" ? toggle : error,
    querySelectorAll: () => ["csv", "xlsx"].map(format => ({
      dataset: {format}, addEventListener(type, handler) { actions[format] = handler; }
    }))
  };
  class DataTable {
    static isDataTable() { return Boolean(filtered); }
    rows(options) {
      assert.deepEqual({...options}, {search: "applied", order: "applied", page: "all"});
      return {nodes: () => filtered};
    }
  }
  class Workbook {
    addWorksheet(title) { sheet.title = title; return sheet; }
    xlsx = {writeBuffer: async () => new Uint8Array([1])};
  }
  const window = {DataTable};
  vm.runInNewContext(source, {
    window, DataTable, Blob,
    bootstrap: {Dropdown: {getInstance: () => ({hide() { toggle.closed = !toggle.disabled; }})}},
    document: {
      addEventListener: (type, handler) => handler(),
      querySelectorAll: () => [menu],
      getElementById: () => table,
      createElement: () => ({click() { downloads.push(this); }}),
      head: {append(script) {
        if (failExcel) return script.onerror();
        window.ExcelJS = {Workbook};
        script.onload();
      }}
    },
    MutationObserver: class {
      constructor(callback) { body.update = callback; }
      observe() {}
    },
    URL: {createObjectURL: file => file, revokeObjectURL() {}},
    setTimeout: handler => handler()
  });
  return {body, toggle, error, actions, downloads, sheet, window};
}

test("CSV uses the filtered order across all pages and quotes German text safely", async () => {
  const current = row("0001", '  =Tür; "Grün" \n Hohe Priorität ');
  const state = fixture({
    header: row("Nummer", "Titel"), visible: [current],
    filtered: [row("0003", "Müller & Sohn"), current]
  });
  await state.actions.csv();
  const [file] = state.downloads;
  assert.equal(file.download, "liste.csv");
  const content = Buffer.from(await file.href.arrayBuffer()).toString("utf8");
  assert.equal(content, '\uFEFF"Nummer";"Titel"\r\n"0003";"Müller & Sohn"\r\n"0001";"\'=Tür; ""Grün"" Hohe Priorität"\r\n');
  assert.equal(state.window.ExcelJS, undefined);
});

test("Excel uses the current rows with literal text and leading zeros", async () => {
  const state = fixture({header: row("IdNum", "Adresse/Lage"), visible: []});
  assert.equal(state.toggle.disabled, true);
  state.body.rows = [row("Keine passenden Objekte.")];
  state.body.update();
  await state.actions.csv();
  assert.equal(state.downloads.length, 0);
  state.body.rows = [row("0007", "Alt"), row("0008", "Neu")];
  state.body.update();
  state.body.rows = [row("0008", "=Text\n 1. OG")];
  state.body.update();
  await state.actions.xlsx();
  assert.equal(state.toggle.closed, true);
  assert.equal(state.downloads[0].download, "liste.xlsx");
  assert.equal(state.sheet.title, "Übersicht");
  assert.deepEqual([...state.sheet.rows], [["IdNum", "Adresse/Lage"], ["0008", "=Text 1. OG"]]);
  assert.equal(state.sheet.autoFilter.to.row, 2);
  assert.equal(state.sheet.autoFilter.to.column, 2);
});

test("a failed Excel download leaves the CSV option available", async () => {
  const state = fixture({header: row("A", "B"), visible: [row("1", "2")], failExcel: true});
  await state.actions.xlsx();
  assert.equal(state.error.hidden, false);
  assert.match(state.error.textContent, /Export ist fehlgeschlagen/);
  assert.equal(state.toggle.disabled, false);
  await state.actions.csv();
  assert.equal(state.error.hidden, true);
  assert.equal(state.downloads.length, 1);
});

test("CSV and Excel omit the checkbox column but include every filtered data row", async () => {
  const header = row("Alle Treffer auswählen", "IdNum", "Adresse/Lage");
  header.cells[0].dataset = {export: "false"};
  const first = row("", "0001", "Domplatz");
  const second = row("", "0002", "Markt");
  const state = fixture({header, visible: [second], filtered: [second, first]});
  await state.actions.csv();
  await state.actions.xlsx();
  const csv = await state.downloads[0].href.text();
  assert.equal(csv, '"IdNum";"Adresse/Lage"\r\n"0002";"Markt"\r\n"0001";"Domplatz"\r\n');
  assert.deepEqual([...state.sheet.rows], [["IdNum", "Adresse/Lage"], ["0002", "Markt"], ["0001", "Domplatz"]]);
  assert.equal(state.sheet.autoFilter.to.column, 2);
});
