const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

class Element {
    constructor(tag = "div") {
        this.tagName = tag.toUpperCase(); this.children = []; this.parent = null; this.dataset = {};
        this.listeners = {}; this.style = {}; this.value = ""; this._text = ""; this.disabled = false;
        const classes = new Set();
        this.classList = {
            add: value => classes.add(value), remove: value => classes.delete(value), contains: value => classes.has(value),
            toggle: (value, force) => force ? classes.add(value) : classes.delete(value),
        };
    }
    set textContent(value) { this._text = String(value); this.replaceChildren(); }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
    set innerHTML(value) { throw new Error("Unsafe HTML: " + value); }
    appendChild(child) {
        if (child.parent) child.parent.children = child.parent.children.filter(item => item !== child);
        child.parent = this; this.children.push(child); return child;
    }
    append(...children) { for (const child of children) this.appendChild(child); }
    replaceChildren(...children) { for (const child of this.children) child.parent = null; this.children = []; this.append(...children); }
    addEventListener(name, handler) { this.listeners[name] = handler; }
    setAttribute(name, value) { this[name] = value; }
    querySelectorAll(selector) {
        const tags = selector.split(",").map(item => item.trim().toUpperCase());
        return this.children.flatMap(child => [...(tags.includes(child.tagName) ? [child] : []), ...child.querySelectorAll(selector)]);
    }
    focus() { this.focused = true; }
    click() { return this.disabled ? undefined : this.listeners.click?.(); }
}

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/tenant_contacts.js"), "utf8");
const payload = {agreement_id: 404, partners: [{person_id: 11, name: "Erika <Muster>", phones: [
    {id: 71, type_id: 1, number: "02306 123", comment: "Nur vormittags", revision: "first-revision"},
    {id: 72, type_id: 3, number: "02306 123", comment: "", revision: "second-revision"},
]}, {person_id: 12, name: "Zweite Person", phones: []}], incomplete: false};
const response = (body, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => body});
const settle = () => new Promise(resolve => setImmediate(resolve));

function setup(handler = () => response(payload), commissionId = "", preferences = []) {
    const names = ["tenantContacts", "objectSummary", "tenantContactsList", "tenantContactsStatus", "tenantContactsRefresh",
        "tenantPhoneEditor", "tenantPhoneEditorTitle", "tenantPhoneType", "tenantPhoneNumber", "tenantPhoneComment",
        "tenantPhoneSave", "tenantPhoneCancel", "tenantPhoneDelete", "preferredContactRefs"];
    const elements = Object.fromEntries(names.map(name => [name, new Element(name.match(/Save|Cancel|Delete|Refresh/) ? "button" : name.match(/Number/) ? "input" : name.match(/Type/) ? "select" : name.match(/Comment/) ? "textarea" : "div")]));
    elements.tenantContacts.dataset = {url: "/admin/tenant-contacts", csrfToken: "csrf-token", commissionId,
        preferencesUrl: `/admin/commissions/${commissionId}/preferred-contacts`};
    elements.preferredContactRefs.value = JSON.stringify(preferences);
    elements.tenantContacts.appendChild(elements.preferredContactRefs);
    elements.tenantContacts.append(elements.tenantContactsRefresh, elements.tenantContactsStatus, elements.tenantContactsList, elements.tenantPhoneEditor);
    elements.tenantPhoneEditor.append(...["tenantPhoneType", "tenantPhoneNumber", "tenantPhoneComment", "tenantPhoneSave", "tenantPhoneCancel", "tenantPhoneDelete"].map(name => elements[name]));
    const calls = [];
    const sandbox = {document: {getElementById: name => elements[name], createElement: tag => new Element(tag), addEventListener: (name, handler) => handler()},
        window: {location: {origin: "https://example.invalid"}, confirm: () => true}, URL, AbortController, Error, TypeError, SyntaxError,
        fetch: async (url, options) => {const call = {url: new URL(url, "https://example.invalid"), options}; calls.push(call); return handler(call);}};
    vm.runInNewContext(source, sandbox);
    return {elements, calls, sandbox,
        select: async (objectId = 4, objectType = "license_agreement") => {
            elements.objectSummary.replaceChildren();
            elements.objectSummary.listeners["commission-object-selected"]({detail: {object_id: objectId, object_type: objectType}});
            await settle();
        },
        buttons: () => elements.tenantContactsList.querySelectorAll("button").filter(item => item.dataset.preferredContact !== "true"),
        stars: () => elements.tenantContactsList.querySelectorAll("button").filter(item => item.dataset.preferredContact === "true"),
        async click(name) {await elements[name].click(); await settle();},
    };
}

test("selected contracts show all separately editable numbers, notes and partners without numbers", async () => {
    const state = setup();
    assert.equal(state.calls.length, 0);
    await state.select();
    assert.match(state.elements.tenantContactsList.textContent, /Erika <Muster>/);
    assert.equal(state.elements.tenantContactsList.textContent.split("02306 123").length - 1, 2);
    assert.match(state.elements.tenantContactsList.textContent, /Nur vormittags/);
    assert.match(state.elements.tenantContactsList.textContent, /Keine Rufnummer hinterlegt/);
    assert.equal(state.buttons().length, 4);
    assert.equal(state.calls[0].url.searchParams.get("object_id"), "4");
    assert.equal(state.calls[0].options.cache, "no-store");
    assert.equal(state.elements.tenantContacts.parent, state.elements.objectSummary);
    await state.select(2, "building");
    assert.equal(state.elements.tenantContacts.classList.contains("d-none"), true);
    assert.equal(state.calls.length, 1);
});

test("the detail component starts its own deferred request with the saved order context", async () => {
    const state = setup(undefined, "123");
    await settle();
    assert.equal(state.calls.length, 1);
    assert.equal(state.calls[0].url.searchParams.get("commission_id"), "123");
    assert.equal(state.calls[0].url.searchParams.has("object_id"), false);
    assert.match(state.elements.tenantContactsList.textContent, /Zweite Person/);
});

test("late responses cannot reveal contacts from a previous contract or replace the current result", async () => {
    let finish;
    const state = setup(call => call.url.searchParams.get("object_id") === "4"
        ? new Promise(resolve => {finish = resolve;}) : response({...payload, partners: [{person_id: 99, name: "Aktueller Vertrag", phones: []}]}));
    await state.select();
    await state.select(5);
    finish(response(payload));
    await settle();
    assert.match(state.elements.tenantContactsList.textContent, /Aktueller Vertrag/);
    assert.doesNotMatch(state.elements.tenantContactsList.textContent, /Erika/);
    assert.equal(state.calls[0].options.signal.aborted, true);
});

test("adding sends the chosen type and comment with CSRF and prevents duplicate submissions", async () => {
    let finish;
    const state = setup(call => call.options.method ? new Promise(resolve => {finish = resolve;}) : response(payload));
    await state.select();
    state.buttons()[3].click();
    state.elements.tenantPhoneNumber.value = "+49 171 1234567";
    state.elements.tenantPhoneType.value = "3";
    state.elements.tenantPhoneComment.value = "Abends erreichbar";
    const pending = state.elements.tenantPhoneSave.click();
    state.elements.tenantPhoneSave.click();
    const write = state.calls.at(-1);
    assert.equal(write.options.method, "POST");
    assert.equal(write.options.headers["X-CSRFToken"], "csrf-token");
    assert.deepEqual(JSON.parse(write.options.body), {person_id: 12, number: "+49 171 1234567", type_id: 3, comment: "Abends erreichbar"});
    assert.equal(state.calls.length, 2);
    assert.equal(state.elements.tenantPhoneSave.disabled, true);
    finish(response({saved: true}, 201));
    await pending;
    assert.equal(state.calls.length, 3);
    assert.match(state.elements.tenantContactsStatus.textContent, /Rufnummer gespeichert/);
});

test("editing and deleting equal numbers target the selected contact ID and original revision", async () => {
    const state = setup(call => response(call.options.method ? {saved: true} : payload));
    await state.select();
    state.buttons()[2].click();
    state.elements.tenantPhoneNumber.value = "0171 7777777";
    await state.click("tenantPhoneSave");
    const update = state.calls.find(call => call.options.method === "PUT");
    assert.equal(JSON.parse(update.options.body).phone_id, 72);
    assert.equal(JSON.parse(update.options.body).revision, "second-revision");
    state.buttons()[2].click();
    await state.click("tenantPhoneDelete");
    const deletion = state.calls.find(call => call.options.method === "DELETE");
    assert.deepEqual(JSON.parse(deletion.options.body), {person_id: 11, phone_id: 72, revision: "second-revision"});
    assert.match(state.elements.tenantContactsStatus.textContent, /Rufnummer gelöscht/);
});

test("conflicts and uncertain network outcomes require a refresh before another mutation", async () => {
    for (const network of [false, true]) {
        const state = setup(call => {
            if (!call.options.method) return response(payload);
            if (network) throw new TypeError("Failed to fetch");
            return response({message: "Die Rufnummer wurde inzwischen geändert.", refresh_required: true}, 409);
        });
        await state.select();
        state.buttons()[1].click();
        await state.click("tenantPhoneSave");
        assert.equal(state.elements.tenantPhoneSave.disabled, true);
        assert.equal(state.elements.tenantContactsRefresh.disabled, false);
        assert.doesNotMatch(state.elements.tenantContactsStatus.textContent, /Failed to fetch|gespeichert/);
        await state.click("tenantPhoneSave");
        assert.equal(state.calls.length, 2);
        await state.click("tenantContactsRefresh");
        assert.equal(state.elements.tenantPhoneSave.disabled, false);
    }
});

test("a failed refresh after saving preserves the confirmed outcome and never repeats the write", async () => {
    let reads = 0;
    const state = setup(call => call.options.method ? response({saved: true})
        : ++reads === 1 ? response(payload) : response({message: "Wowiport ist nicht erreichbar."}, 502));
    await state.select();
    state.buttons()[1].click();
    await state.click("tenantPhoneSave");
    assert.match(state.elements.tenantContactsStatus.textContent, /Rufnummer gespeichert.*nicht erreichbar/);
    assert.equal(state.calls.filter(call => call.options.method).length, 1);
    assert.equal(state.elements.tenantContactsList.textContent, "");
});

test("contract switches ignore outstanding writes and Enter in the editor cannot submit the order", async () => {
    let finish;
    const state = setup(call => call.options.method ? new Promise(resolve => {finish = resolve;}) : response(payload));
    await state.select();
    state.buttons()[1].click();
    const pending = state.elements.tenantPhoneSave.click();
    await state.select(5);
    finish(response({saved: true}));
    await pending;
    assert.equal(state.calls.length, 3);
    assert.doesNotMatch(state.elements.tenantContactsStatus.textContent, /gespeichert/);
    let prevented = false;
    state.elements.tenantContacts.listeners.keydown({key: "Enter", target: state.elements.tenantPhoneNumber, preventDefault: () => {prevented = true;}});
    assert.equal(prevented, true);
    prevented = false;
    state.elements.tenantContacts.listeners.keydown({key: "Enter", target: state.elements.tenantPhoneSave, preventDefault: () => {prevented = true;}});
    assert.equal(prevented, false);
});

test("validation errors allow corrections and incomplete data is visibly identified", async () => {
    const state = setup(call => call.options.method ? response({message: "Bitte eine gültige Rufnummer eingeben."}, 400)
        : response({...payload, incomplete: true}));
    await state.select();
    assert.match(state.elements.tenantContactsStatus.textContent, /nicht sicher.*Gültigkeit/);
    state.buttons()[1].click();
    state.elements.tenantPhoneNumber.value = "";
    await state.click("tenantPhoneSave");
    assert.equal(state.elements.tenantPhoneSave.disabled, false);
    assert.match(state.elements.tenantContactsStatus.textContent, /gültige Rufnummer/);
});

test("multiple draft preferences are stored with the order and cleared on a contract switch", async () => {
    const state = setup();
    await state.select();
    await state.stars()[0].click();
    await state.stars()[1].click();
    assert.deepEqual(JSON.parse(state.elements.preferredContactRefs.value), [
        {agreement_id: 404, person_id: 11, phone_id: 71}, {agreement_id: 404, person_id: 11, phone_id: 72},
    ]);
    assert.equal(state.calls.length, 1);
    assert.equal(state.stars()[0]["aria-pressed"], "true");
    await state.stars()[0].click();
    assert.equal(JSON.parse(state.elements.preferredContactRefs.value).length, 1);
    await state.select(5);
    assert.deepEqual(JSON.parse(state.elements.preferredContactRefs.value), []);
});

test("initial draft selections survive loading and refresh without being written to Wowiport", async () => {
    const state = setup(undefined, "", [{agreement_id: 404, person_id: 11, phone_id: 72}]);
    await state.select();
    assert.equal(state.stars()[1]["aria-pressed"], "true");
    await state.click("tenantContactsRefresh");
    assert.equal(state.stars()[1]["aria-pressed"], "true");
    assert.equal(state.calls.some(call => call.options.method), false);
});

test("saved order preferences use their own endpoint and preserve several selected numbers", async () => {
    const first = {agreement_id: 404, person_id: 11, phone_id: 71};
    const second = {agreement_id: 404, person_id: 11, phone_id: 72};
    const state = setup(call => response({...payload, saved: true,
        preferred_contact_refs: call.options.method ? [first, second] : [second]}), "123");
    await settle();
    assert.equal(state.stars()[1]["aria-pressed"], "true");
    await state.stars()[0].click();
    const call = state.calls.at(-1);
    assert.equal(call.url.pathname, "/admin/commissions/123/preferred-contacts");
    assert.deepEqual(JSON.parse(call.options.body), {...first, preferred: true});
    assert.equal(call.options.headers["X-CSRFToken"], "csrf-token");
    assert.equal(state.stars().every(item => item["aria-pressed"] === "true"), true);
});

test("favorite controls cannot discard an unsaved phone edit", async () => {
    const state = setup();
    await state.select();
    state.buttons()[1].click();
    state.elements.tenantPhoneNumber.value = "0171 7777777";
    assert.equal(state.stars()[0].disabled, true);
    await state.stars()[0].click();
    assert.equal(state.elements.tenantPhoneNumber.value, "0171 7777777");
    assert.deepEqual(JSON.parse(state.elements.preferredContactRefs.value), []);
    await state.click("tenantPhoneCancel");
    assert.equal(state.stars()[0].disabled, false);
});
