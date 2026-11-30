const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/commission_tenant_charge.js"), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor() {
        this.value = "";
        this.checked = false;
        this.disabled = false;
        this.hidden = false;
        this.dataset = {};
        this.children = [];
        this.listeners = {};
    }
    addEventListener(name, handler) { this.listeners[name] = handler; }
    replaceChildren(...children) { this.children = children; this.value = children[0]?.value || ""; }
    add(option) { this.children.push(option); }
}

function form({checked = true, selection = "", type = "license_agreement", identity = "10", available = true} = {}) {
    const elements = Object.fromEntries([
        "tenantChargeFields", "commissionType", "objectType", "objectId", "tenantChargeCurrent",
        "tenantChargeRecipient", "tenantChargeNotice", "tenantChargeRetry", "objectSummary",
    ].map(name => [name, new Element()]));
    elements.tenantChargeFields.dataset = {url: "/recipients", selection};
    elements.commissionType.value = "100";
    elements.commissionType.selectedOptions = [{dataset: {tenantCharge: "true"}}];
    elements.objectType.value = type;
    elements.objectId.value = identity;
    elements.tenantChargeCurrent.checked = checked;
    const state = {
        elements, calls: [],
        payload: {current_available: available, items: [
            {value: "4004:5000", label: "Aktueller Mieter", suggested: false},
            {value: "9000:8101", label: "Ehemalige Mieterin", suggested: true},
        ]},
    };
    vm.runInNewContext(source, {
        document: {getElementById: name => elements[name]},
        Option: class { constructor(text, value) { this.textContent = text; this.value = value; } },
        AbortController, URLSearchParams,
        fetch: async url => {
            state.calls.push(url);
            return {ok: true, json: async () => state.payload};
        },
    });
    return state;
}

test("the first object selection keeps the commissioned tenant selected by default", async () => {
    const state = form({type: "", identity: ""});
    await settle();
    assert.equal(state.calls.length, 0);
    state.elements.objectType.value = "license_agreement";
    state.elements.objectId.value = "10";
    await state.elements.objectSummary.listeners["commission-object-selected"]();
    assert.equal(state.elements.tenantChargeCurrent.checked, true);
    assert.equal(state.elements.tenantChargeCurrent.disabled, false);
    assert.equal(state.elements.tenantChargeRecipient.disabled, true);
});

test("a restored former tenant selection remains selected after a failed form submission", async () => {
    const state = form({checked: false, selection: "9000:8101"});
    await settle();
    assert.equal(state.elements.tenantChargeCurrent.checked, false);
    assert.equal(state.elements.tenantChargeRecipient.disabled, false);
    assert.equal(state.elements.tenantChargeRecipient.value, "9000:8101");
    assert.match(state.elements.tenantChargeRecipient.children[2].textContent, /Vorschlag Vormieter/);
});

test("a manual former tenant choice survives a recipient reload for the same object", async () => {
    const state = form();
    await settle();
    state.elements.tenantChargeCurrent.checked = false;
    state.elements.tenantChargeCurrent.listeners.change();
    state.elements.tenantChargeRecipient.value = "9000:8101";
    state.elements.tenantChargeRecipient.listeners.change();
    await state.elements.tenantChargeRetry.listeners.click();
    await settle();
    assert.equal(state.elements.tenantChargeCurrent.checked, false);
    assert.equal(state.elements.tenantChargeRecipient.value, "9000:8101");
});

test("a missing or ambiguous commissioned tenant requires an explicit recipient choice", async () => {
    const state = form({available: false});
    await settle();
    assert.equal(state.elements.tenantChargeCurrent.checked, false);
    assert.equal(state.elements.tenantChargeCurrent.disabled, true);
    assert.equal(state.elements.tenantChargeRecipient.disabled, false);
    assert.equal(state.elements.tenantChargeRecipient.value, "");
});

test("changing the object clears the previous recipient and restores the current tenant default", async () => {
    const state = form({checked: false, selection: "9000:8101"});
    await settle();
    state.elements.objectId.value = "11";
    await state.elements.objectSummary.listeners["commission-object-selected"]();
    assert.equal(state.elements.tenantChargeCurrent.checked, true);
    assert.equal(state.elements.tenantChargeRecipient.value, "");
    assert.equal(state.elements.tenantChargeRecipient.disabled, true);
});

test("ordinary order types disable the tenant charge fields", async () => {
    const state = form();
    await settle();
    state.elements.commissionType.selectedOptions[0].dataset.tenantCharge = "false";
    await state.elements.commissionType.listeners.change();
    assert.equal(state.elements.tenantChargeFields.hidden, true);
    assert.equal(state.elements.tenantChargeFields.disabled, true);
});
