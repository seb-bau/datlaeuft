const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/commission_tab_order.js"), "utf8");
const defaults = ["order", "time", "infos", "photos", "materials", "history"];

function page() {
    const input = {value: ""};
    const status = {textContent: ""};
    const state = {focused: null};
    const list = {
        children: [],
        insertBefore(row, neighbor) {
            this.children.splice(this.children.indexOf(row), 1);
            this.children.splice(this.children.indexOf(neighbor), 0, row);
        },
    };
    const root = {
        querySelector: selector => selector === "[data-tab-order-list]" ? list : selector === "[data-tab-order-value]" ? input : status,
        addEventListener: (name, callback) => { state.click = callback; },
        contains: button => list.children.some(row => Object.values(row.buttons).includes(button)),
    };
    list.children = defaults.map(tabId => {
        const row = {
            dataset: {tabId},
            get previousElementSibling() { return list.children[list.children.indexOf(this) - 1]; },
            get nextElementSibling() { return list.children[list.children.indexOf(this) + 1]; },
            querySelector(selector) {
                if (selector === "[data-tab-title]") return {textContent: tabId === "time" ? "Zeit" : tabId};
                return this.buttons[selector.includes('"up"') ? "up" : "down"];
            },
        };
        row.buttons = Object.fromEntries(["up", "down"].map(direction => [direction, {
            dataset: {tabOrderMove: direction},
            disabled: false,
            closest(selector) { return selector === "[data-tab-id]" ? row : this; },
            focus() { state.focused = this; },
        }]));
        return row;
    });
    vm.runInNewContext(source, {document: {querySelectorAll: () => [root]}});
    state.move = (tabId, direction) => {
        const row = list.children.find(item => item.dataset.tabId === tabId);
        state.click({target: row.buttons[direction]});
    };
    return Object.assign(state, {input, status, list});
}

test("up and down moves serialize the visible order and keep every tab exactly once", () => {
    const state = page();
    assert.deepEqual(JSON.parse(state.input.value), defaults);
    state.move("time", "up");
    assert.deepEqual(JSON.parse(state.input.value), ["time", "order", "infos", "photos", "materials", "history"]);
    assert.equal(state.status.textContent, "Zeit: Position 1 von 6.");
    assert.equal(state.focused, state.list.children[0].buttons.down);
    state.move("time", "down");
    state.move("materials", "down");
    assert.deepEqual(JSON.parse(state.input.value), ["order", "time", "infos", "photos", "history", "materials"]);
    assert.equal(new Set(JSON.parse(state.input.value)).size, 6);
    assert.equal(state.focused, state.list.children[5].buttons.up);
});

test("boundary buttons stay disabled and cannot discard or wrap tabs", () => {
    const state = page();
    state.move("order", "up");
    state.move("history", "down");
    assert.deepEqual(JSON.parse(state.input.value), defaults);
    assert.equal(state.list.children[0].buttons.up.disabled, true);
    assert.equal(state.list.children[5].buttons.down.disabled, true);
    state.move("time", "up");
    assert.equal(state.list.children[0].buttons.up.disabled, true);
    assert.equal(state.list.children[1].buttons.up.disabled, false);
});
