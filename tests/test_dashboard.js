const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function dialog(initialScope = "mine", selected = false, open = false) {
    const listeners = new Map();
    const scope = {
        value: initialScope, messages: [], reported: 0,
        addEventListener(name, callback) { listeners.set(`scope:${name}`, callback); },
        dispatchEvent(event) { listeners.get(`scope:${event.type}`)?.(); },
        setCustomValidity(message) { this.messages.push(message); },
        reportValidity() { this.reported += 1; },
    };
    const own = {checked: false};
    const users = {hidden: false, selected, querySelector() { return own; }};
    const tile = {
        querySelector(selector) {
            if (selector === "[data-dashboard-scope]") return scope;
            if (selector === "[data-dashboard-users]") return users;
            return users.selected || own.checked ? {} : null;
        },
    };
    const form = {
        resets: 0,
        querySelectorAll(selector) { return selector === "[data-dashboard-tile]" ? [tile] : [scope]; },
        addEventListener(name, callback) { listeners.set(`form:${name}`, callback); },
        reset() { this.resets += 1; scope.value = initialScope; users.selected = selected; own.checked = false; },
    };
    const modal = {
        dataset: {open: String(open)}, shown: 0,
        addEventListener(name, callback) { listeners.set(`modal:${name}`, callback); },
    };
    const document = {
        getElementById(id) { return id === "dashboardSettingsForm" ? form : modal; },
        addEventListener(name, callback) { listeners.set(`document:${name}`, callback); },
    };
    const bootstrap = {Modal: {getOrCreateInstance: () => ({show: () => { modal.shown += 1; }})}};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/js/dashboard.js"), "utf8"), {
        document, bootstrap, Event: class { constructor(type) { this.type = type; } },
    });
    listeners.get("document:DOMContentLoaded")();
    return {scope, users, own, form, modal, listeners};
}

test("switching the dashboard scope preserves the selected deputies", () => {
    const state = dialog("selected", true);
    assert.equal(state.users.hidden, false);
    state.scope.value = "all";
    state.listeners.get("scope:change")();
    assert.equal(state.users.hidden, true);
    assert.equal(state.users.selected, true);
    state.scope.value = "selected";
    state.listeners.get("scope:change")();
    assert.equal(state.users.hidden, false);
    assert.equal(state.users.selected, true);
});

test("saving an empty explicit selection is blocked with a German validation message", () => {
    const state = dialog("selected", false);
    let prevented = false;
    state.listeners.get("form:submit")({submitter: {value: "save"}, preventDefault() { prevented = true; }});
    assert.equal(prevented, true);
    assert.equal(state.scope.reported, 1);
    assert.equal(state.scope.messages[0], "Bitte mindestens einen Benutzer auswählen.");
});

test("reset remains available when the edited selection is empty", () => {
    const state = dialog("selected", false);
    state.listeners.get("form:submit")({submitter: {value: "reset"}, preventDefault() { assert.fail("Zurücksetzen wurde blockiert"); }});
    assert.equal(state.scope.reported, 0);
});

test("closing the dialog discards edits and restores the saved scope", () => {
    const state = dialog("selected", true);
    state.scope.value = "mine";
    state.users.selected = false;
    state.listeners.get("scope:change")();
    state.listeners.get("modal:hidden.bs.modal")();
    assert.equal(state.form.resets, 1);
    assert.equal(state.scope.value, "selected");
    assert.equal(state.users.selected, true);
    assert.equal(state.users.hidden, false);
});

test("a rejected server selection reopens the settings dialog", () => {
    assert.equal(dialog("mine", false, true).modal.shown, 1);
    assert.equal(dialog().modal.shown, 0);
});

test("switching to selected users always checks the current user while allowing deselection", () => {
    const state = dialog("mine");
    state.scope.value = "selected";
    state.listeners.get("scope:change")();
    assert.equal(state.own.checked, true);
    state.own.checked = false;
    state.listeners.get("scope:change")();
    assert.equal(state.own.checked, false);
    state.scope.value = "all";
    state.listeners.get("scope:change")();
    state.scope.value = "selected";
    state.listeners.get("scope:change")();
    assert.equal(state.own.checked, true);
});

test("opening or resetting a saved selection does not add an explicitly excluded current user", () => {
    const state = dialog("selected", true);
    assert.equal(state.own.checked, false);
    state.scope.value = "all";
    state.listeners.get("scope:change")();
    state.listeners.get("modal:hidden.bs.modal")();
    assert.equal(state.scope.value, "selected");
    assert.equal(state.own.checked, false);
});
