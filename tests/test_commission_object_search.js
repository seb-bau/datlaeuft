const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/commission_form.js"), "utf8");

function functionSource(name) {
    let start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1);
    if (source.slice(start - 6, start) === "async ") {
        start -= 6;
    }
    const remainder = source.slice(start);
    const next = /\n {4}(?:async )?function /.exec(remainder);
    return next ? remainder.slice(0, next.index) : remainder;
}

class Element {
    constructor(tag = "div") {
        this.tag = tag;
        this.children = [];
        this.listeners = {};
        this.dataset = {};
        this.classList = {add() {}, remove() {}};
        this.value = "";
        this._text = "";
    }
    set value(value) { this._value = String(value); }
    get value() { return this._value; }
    set textContent(value) { this._text = String(value); this.children = []; }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
    appendChild(child) { this.children.push(child); }
    prepend(child) { this.children.unshift(child); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this._text = ""; this.children = children; }
    addEventListener(name, handler) { this.listeners[name] = handler; }
    setAttribute(name, value) { this[name] = value; }
    dispatchEvent(event) { this.listeners[event.type]?.(event); }
    click() { this.listeners.click(); }
}

function form(items = []) {
    const sandbox = {
        document: {createElement: tag => new Element(tag)},
        window: {location: {origin: "https://example.invalid"}},
        URL, CustomEvent: class {constructor(type, options) {this.type = type; this.detail = options.detail;}},
        canCreate: true, objectSearchUrl: "/objects/search", objectSearchRequestId: 0,
        fetch: async () => ({ok: true, json: async () => ({items})}),
        tenantNotificationPreference: "true", scheduled: [],
        updateFieldState() {}, updateObjectState() {}, updateAssignmentControls() {}, updateAssignmentPreview() {},
        hasAssignmentRuleValue: () => false, isInternalAssignmentLocked: () => false,
        applyAutomaticValue: (element, value) => { element.value = value; },
        clearAutomaticValue: element => { element.value = ""; },
    };
    for (const name of ["objectType", "objectId", "objectSummary", "objectResults", "objectSearchContext", "notifyTenants", "companyCode", "craftsmanUser", "submitCommission"]) {
        sandbox[name] = new Element();
    }
    sandbox.objectSearchContext.value = "address";
    sandbox.scheduleObjectSearch = delay => sandbox.scheduled.push(delay);
    vm.createContext(sandbox);
    vm.runInContext([
        "objectTypeLabel", "ticketAttachmentsReady", "objectHeading", "objectIcon", "groupedObjectResults", "futureContractBadge", "retrospectiveCommissionSelected", "updateTenantNotificationOptions", "objectText",
        "selectObject", "showObjectSearchMessage", "loadObjects",
    ].map(functionSource).join("\n"), sandbox);
    const listenerStart = source.indexOf("    objectSearchContext.addEventListener(");
    const listenerEnd = source.indexOf("    objectSearch.addEventListener(", listenerStart);
    assert.ok(listenerStart >= 0 && listenerEnd > listenerStart);
    vm.runInContext(source.slice(listenerStart, listenerEnd), sandbox);
    return sandbox;
}

const building = {
    object_type: "building", object_id: 2, label: "Musterstraße 1", company_code: {erp_id: 77},
    building: {erp_id: 2002, id_num: "GE-1", address: "Musterstraße 1"}, economic_unit: {erp_id: 1001, id_num: "WE-1"},
};
const futureContract = {
    ...building, object_type: "license_agreement", object_id: 4, label: "Künftiger Mieter",
    tenant_name: "Künftiger Mieter", is_future: true, is_vacancy: false,
    license_agreement: {erp_id: 4004, id_num: "MV-1", start_date: "2027-01-01"},
    use_unit: {erp_id: 3003, id_num: "NE-1", floor: "1. OG", position: "links", description: "Wohnung am Innenhof", address: "Musterstraße 1"},
};

test("building search renders future tenants and selects the contract as the order target", async () => {
    const state = form([building, futureContract]);
    await state.loadObjects("Musterstraße", "address");
    const [buildingButton, contractButton] = state.objectResults.children;
    assert.ok(contractButton.children[0].textContent.startsWith("Künftiger Mieter"));
    assert.match(contractButton.children[0].className, /fw-semibold/);
    assert.doesNotMatch(contractButton.children[0].textContent, /MV-1/);
    assert.match(contractButton.children[1].textContent, /Vertrag MV-1/);
    assert.match(contractButton.textContent, /Vertrag ab 01\.01\.2027/);
    const badge = contractButton.children[0].children[1];
    assert.match(badge.className, /bg-primary-subtle/);
    contractButton.click();
    assert.equal(state.objectType.value, "license_agreement");
    assert.equal(state.objectId.value, "4");
    assert.equal(state.objectSearchContext.value, "address");
    assert.match(state.objectSummary.textContent, /Vertrag ab 01\.01\.2027/);
    assert.ok(state.objectSummary.children[0].textContent.startsWith("Mietvertrag"));
    assert.doesNotMatch(state.objectSummary.textContent, /Künftiger Mieter/);
    assert.doesNotMatch(state.objectSummary.children[0].textContent, /MV-1/);
    assert.match(state.objectSummary.children[1].textContent, /Vertrag MV-1/);
    assert.equal(state.notifyTenants.disabled, false);
    assert.equal(state.submitCommission.disabled, false);
    buildingButton.click();
    assert.equal(state.objectType.value, "building");
    assert.equal(state.objectId.value, "2");
    assert.equal(state.notifyTenants.disabled, true);
    assert.doesNotMatch(state.objectSummary.textContent, /Vertrag ab/);
});

test("changing the search mode preserves the explicitly selected order target", () => {
    const state = form();
    state.selectObject(futureContract);
    state.objectSearchContext.value = "use_unit";
    state.objectSearchContext.listeners.change();
    assert.equal(state.objectType.value, "license_agreement");
    assert.equal(state.objectId.value, "4");
    assert.equal(state.submitCommission.disabled, false);
    assert.deepEqual(state.scheduled, [0]);
});

test("building results have distinct icons and keep each smaller contract below its own building", async () => {
    const secondBuilding = {...building, object_id: 20, building: {erp_id: 2020, id_num: "GE-2"}};
    const secondContract = {...futureContract, object_id: 40, building: secondBuilding.building, tenant_name: "Anderer Mieter"};
    const state = form([building, secondContract, secondBuilding, futureContract]);
    await state.loadObjects("Muster", "address");
    const buttons = state.objectResults.children;
    assert.match(buttons[0].children[0].children[0].className, /bi-house-door/);
    assert.match(buttons[1].children[0].children[0].className, /bi-file-earmark-text/);
    assert.match(buttons[1].textContent, /Künftiger Mieter/);
    assert.match(buttons[1].className, /commission-object-child/);
    assert.doesNotMatch(buttons[2].className, /commission-object-child/);
    assert.match(buttons[3].textContent, /Anderer Mieter/);
    assert.match(buttons[3]["aria-label"], /Mietvertrag/);
    buttons[3].click();
    assert.equal(state.objectId.value, "40");
    const direct = form([futureContract]);
    await direct.loadObjects("Künftiger", "tenant");
    assert.doesNotMatch(direct.objectResults.children[0].className, /commission-object-child/);
});

test("economic search groups each building and contract at their respective indentation levels", async () => {
    const economic = {...building, object_type: "economic_unit", object_id: 1, building: null};
    const secondBuilding = {...building, object_id: 20, building: {erp_id: 2020, id_num: "GE-2"}};
    const secondContract = {...futureContract, object_id: 40, building: secondBuilding.building};
    const state = form([secondContract, building, economic, secondBuilding, futureContract]);
    await state.loadObjects("WE-1", "economic_unit");
    const buttons = state.objectResults.children;
    assert.equal(buttons.length, 5);
    assert.doesNotMatch(buttons[0].className, /commission-object-child/);
    assert.match(buttons[1].textContent, /GE-1/);
    assert.match(buttons[1].className, /commission-object-child/);
    assert.doesNotMatch(buttons[1].className, /commission-object-grandchild/);
    assert.match(buttons[2].textContent, /MV-1/);
    assert.match(buttons[2].className, /commission-object-grandchild/);
    assert.match(buttons[3].textContent, /GE-2/);
    assert.match(buttons[4].className, /commission-object-grandchild/);
    buttons[2].click();
    assert.equal(state.objectType.value, "license_agreement");
    assert.equal(state.objectId.value, "4");
    buttons[1].click();
    assert.equal(state.objectType.value, "building");
});

test("unit search groups contracts under the matching unit while preserving unit selection", async () => {
    const unit = {...futureContract, object_type: "use_unit", object_id: 3, license_agreement: null, tenant_name: null};
    const otherUnit = {...unit, object_id: 30, use_unit: {erp_id: 3030, id_num: "NE-2"}};
    const otherContract = {...futureContract, object_id: 40, use_unit: otherUnit.use_unit, license_agreement: {erp_id: 4040, id_num: "MV-2"}};
    const state = form([otherContract, futureContract, otherUnit, unit]);
    await state.loadObjects("Muster", "use_unit");
    const buttons = state.objectResults.children;
    assert.match(buttons[0].textContent, /NE-2/);
    assert.match(buttons[1].textContent, /MV-2/);
    assert.match(buttons[1].className, /commission-object-child/);
    assert.doesNotMatch(buttons[2].className, /commission-object-child/);
    assert.match(buttons[3].className, /commission-object-child/);
    buttons[2].click();
    assert.equal(state.objectType.value, "use_unit");
    assert.equal(state.objectId.value, "3");
    buttons[3].click();
    assert.equal(state.objectType.value, "license_agreement");
});

test("vacancies remain selectable and never enable tenant notifications", async () => {
    for (const objectType of ["license_agreement", "use_unit"]) {
        const vacancy = {
            ...futureContract, object_type: objectType, label: "Leerstand", tenant_name: null,
            is_vacancy: true, is_future: false,
            license_agreement: objectType === "license_agreement" ? futureContract.license_agreement : null,
        };
        const state = form([vacancy]);
        await state.loadObjects("Musterstraße", "address");
        state.objectResults.children[0].click();
        assert.equal(state.objectType.value, objectType);
        assert.match(state.objectSummary.textContent, /Leerstand/);
        assert.equal(state.objectSummary.textContent.split("Leerstand").length - 1, 1);
        assert.equal(state.notifyTenants.disabled, true);
        assert.equal(state.notifyTenants.value, "false");
        assert.equal(state.submitCommission.disabled, false);
    }
});

test("the future hint is absent for current contracts and other object levels", () => {
    const state = form();
    assert.equal(state.futureContractBadge(building), null);
    assert.equal(state.futureContractBadge({...futureContract, is_future: false}), null);
    assert.equal(state.futureContractBadge({...futureContract, license_agreement: null}), null);
});

test("a retrospective order keeps its object selection but disables tenant notifications", () => {
    const state = form();
    state.document.getElementById = () => ({value: "true"});
    state.selectObject(futureContract);
    assert.equal(state.objectType.value, "license_agreement");
    assert.equal(state.notifyTenants.disabled, true);
    assert.equal(state.notifyTenants.value, "false");
});

test("results and selected summaries display only the selected level number with location and address", async () => {
    const unit = {
        ...futureContract, object_type: "use_unit", label: "NE-1", tenant_name: null,
        license_agreement: null, is_future: false,
    };
    const economic = {
        object_type: "economic_unit", object_id: 1, economic_unit: {id_num: "WE-1", name: "Siedlung"},
    };
    for (const [item, expectedNumber] of [[futureContract, "MV-1"], [unit, "NE-1"], [building, "GE-1"], [economic, "WE-1"]]) {
        const state = form([item]);
        await state.loadObjects("Musterstraße", "all");
        const button = state.objectResults.children[0];
        button.click();
        for (const element of [button, state.objectSummary]) {
            assert.equal(element.textContent.split(expectedNumber).length - 1, 1);
            for (const otherNumber of ["MV-1", "NE-1", "GE-1", "WE-1"].filter(number => number !== expectedNumber)) {
                assert.ok(!element.textContent.includes(otherNumber));
            }
            if (["license_agreement", "use_unit"].includes(item.object_type)) {
                assert.match(element.textContent, /Wohnung am Innenhof/);
                assert.doesNotMatch(element.textContent, /1\. OG/);
                assert.doesNotMatch(element.textContent, /links/);
            }
            if (item.object_type !== "economic_unit") {
                assert.match(element.textContent, /Musterstraße 1/);
            }
        }
    }
});

test("only the location description is displayed alongside the unit address", () => {
    const state = form();
    state.selectObject({
        ...futureContract,
        use_unit: {id_num: "NE-1", floor: "EG", position: "rechts", description: "Hinterhaus", address: "Wehrenboldstraße 94"},
    });
    assert.match(state.objectSummary.textContent, /Wehrenboldstraße 94/);
    assert.doesNotMatch(state.objectSummary.textContent, /Musterstraße 1/);
    assert.equal(state.objectSummary.textContent.split("Hinterhaus").length - 1, 1);
    assert.doesNotMatch(state.objectSummary.textContent, /EG|rechts/);
});

test("missing numbers and descriptions never promote ancestor numbers or other location fields", () => {
    const state = form();
    state.selectObject({
        ...futureContract, license_agreement: {...futureContract.license_agreement, id_num: null},
        use_unit: {...futureContract.use_unit, description: null},
    });
    assert.match(state.objectSummary.textContent, /Mietvertrag/);
    assert.doesNotMatch(state.objectSummary.textContent, /Künftiger Mieter/);
    assert.match(state.objectSummary.textContent, /Musterstraße 1/);
    assert.doesNotMatch(state.objectSummary.textContent, /1\. OG|links/);
    for (const number of ["NE-1", "GE-1", "WE-1"]) {
        assert.ok(!state.objectSummary.textContent.includes(number));
    }
});

test("addresses lead buildings, units and economic units in bold results and selected summaries", async () => {
    const unit = {...futureContract, object_type: "use_unit", license_agreement: null, tenant_name: null};
    const economic = {object_type: "economic_unit", object_id: 1, economic_unit: {id_num: "WE-1", name: "Siedlung", address: "Musterstraße 2"}};
    for (const [item, expected] of [[building, "GE-1 · Musterstraße 1"], [unit, "NE-1 · Musterstraße 1 · Wohnung am Innenhof"], [economic, "WE-1 · Musterstraße 2"]]) {
        const state = form([item]);
        await state.loadObjects("Muster", "all");
        const button = state.objectResults.children[0];
        button.click();
        for (const element of [button, state.objectSummary]) {
            assert.ok(element.children[0].textContent.startsWith(expected));
            assert.match(element.children[0].className, /fw-semibold/);
            assert.equal(element.textContent.split(expected).length - 1, 1);
        }
    }
});

test("selecting an object cannot enable submission before the ticket photo selection has loaded", () => {
    const state = form();
    const ready = {value: ""};
    state.document.getElementById = id => id === "ticketAttachmentSelectionReady" ? ready : null;
    state.selectObject(building);
    assert.equal(state.submitCommission.disabled, true);
    ready.value = "true";
    state.selectObject(building);
    assert.equal(state.submitCommission.disabled, false);
});

test("garage search groups contracts under their garage and keeps both order targets selectable", async () => {
    const first = {...building, is_garage: true, object_type: "use_unit", object_id: 3, use_unit: futureContract.use_unit};
    const second = {...first, object_id: 30, use_unit: {...first.use_unit, erp_id: 3030, id_num: "GAR-2"}};
    const firstContract = {...futureContract, is_garage: true};
    const secondContract = {...firstContract, object_id: 40, use_unit: second.use_unit, license_agreement: {...firstContract.license_agreement, erp_id: 4040}};
    const state = form([secondContract, first, firstContract, second]);
    state.objectSearchContext.value = "garage";
    await state.loadObjects("Musterstraße", "garage");
    const buttons = state.objectResults.children;
    assert.match(buttons[0]["aria-label"], /^Garage:/);
    assert.match(buttons[1]["aria-label"], /^Garagenvertrag:/);
    assert.match(buttons[1].className, /commission-object-child/);
    assert.match(buttons[2]["aria-label"], /GAR-2/);
    assert.match(buttons[3]["aria-label"], /^Garagenvertrag:/);
    buttons[0].click();
    assert.equal(state.objectType.value, "use_unit");
    assert.equal(state.objectId.value, "3");
    assert.equal(state.notifyTenants.disabled, true);
    buttons[3].click();
    assert.equal(state.objectType.value, "license_agreement");
    assert.equal(state.objectId.value, "40");
    assert.equal(state.objectSearchContext.value, "garage");
    assert.match(state.objectSummary.textContent, /Garagenvertrag/);
});

test("garage search explains an empty result in German", async () => {
    const state = form();
    await state.loadObjects("Musterstraße", "garage");
    assert.equal(state.objectResults.textContent, "Keine passenden Garagen oder Garagenverträge gefunden.");
});

test("switching from garage search to tenant and contract search sends the new context and selects the normal contract", async () => {
    const garage = {...futureContract, is_garage: true};
    const normal = {...futureContract, object_id: 40, tenant_name: "Wohnungsmieter", is_future: false,
        use_unit: {...futureContract.use_unit, erp_id: 3030, id_num: "NE-WOHNUNG"},
        license_agreement: {...futureContract.license_agreement, erp_id: 4040, id_num: "MV-WOHNUNG"}};
    const state = form();
    const contexts = [];
    state.fetch = async url => {
        const context = new URL(url).searchParams.get("context");
        contexts.push(context);
        return {ok: true, json: async () => ({items: [context === "garage" ? garage : normal]})};
    };
    for (const context of ["garage", "tenant", "agreement"]) {
        state.objectSearchContext.value = context;
        await state.loadObjects("Mieter", context);
        const button = state.objectResults.children[0];
        if (context === "garage") {
            assert.match(button["aria-label"], /^Garagenvertrag:/);
        } else {
            assert.match(button.textContent, /Wohnungsmieter/);
            assert.doesNotMatch(button["aria-label"], /Garagenvertrag/);
            button.click();
            assert.equal(state.objectType.value, "license_agreement");
            assert.equal(state.objectId.value, "40");
        }
    }
    assert.deepEqual(contexts, ["garage", "tenant", "agreement"]);
});
