document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("tenantContacts");
    if (!root) return;
    const summary = document.getElementById("objectSummary");
    const list = document.getElementById("tenantContactsList");
    const status = document.getElementById("tenantContactsStatus");
    const refresh = document.getElementById("tenantContactsRefresh");
    const editor = document.getElementById("tenantPhoneEditor");
    const title = document.getElementById("tenantPhoneEditorTitle");
    const type = document.getElementById("tenantPhoneType");
    const number = document.getElementById("tenantPhoneNumber");
    const comment = document.getElementById("tenantPhoneComment");
    const save = document.getElementById("tenantPhoneSave");
    const cancel = document.getElementById("tenantPhoneCancel");
    const remove = document.getElementById("tenantPhoneDelete");
    const preferenceField = document.getElementById("preferredContactRefs");
    let preferences = [];
    try { preferences = JSON.parse(preferenceField?.value || "[]"); } catch { preferences = []; }
    if (!Array.isArray(preferences)) preferences = [];
    preferences = preferences.filter(item => item && [item.agreement_id, item.person_id, item.phone_id].every(value => Number.isInteger(value) && value > 0));
    let agreementId = null;
    let contactsPayload = null;
    let context = root.dataset.commissionId ? {commission_id: root.dataset.commissionId} : null;
    let generation = 0;
    let controller = null;
    let selected = null;
    let saving = false;
    let refreshRequired = false;

    function message(text, error = false) {
        status.textContent = text;
        status.className = `mt-2 ${error ? "text-danger" : "text-body-secondary"}`;
    }

    function closeEditor() {
        selected = null;
        editor.classList.add("d-none");
        root.appendChild(editor);
        updateControls();
    }

    function updateControls() {
        for (const control of root.querySelectorAll("button, input, select, textarea")) {
            if (control === preferenceField) continue;
            control.disabled = saving || (refreshRequired && control !== refresh && control !== cancel)
                || (selected !== null && control.dataset.preferredContact === "true");
        }
        root.setAttribute("aria-busy", String(saving));
    }

    function endpoint() {
        const url = new URL(root.dataset.url, window.location.origin);
        for (const [key, value] of Object.entries(context)) url.searchParams.set(key, value);
        return url.toString();
    }

    function edit(partner, phone, container) {
        if (saving || refreshRequired) return;
        selected = {partner, phone};
        title.textContent = `${phone ? "Rufnummer bearbeiten" : "Rufnummer hinzufügen"}: ${partner.name}`;
        type.value = String(phone?.type_id || 1);
        number.value = phone?.number || "";
        comment.value = phone?.comment || "";
        remove.classList.toggle("d-none", !phone);
        container.appendChild(editor);
        editor.classList.remove("d-none");
        number.focus();
        updateControls();
    }

    function button(label, icon, action) {
        const control = document.createElement("button");
        control.type = "button";
        control.className = "btn btn-sm btn-link p-0 flex-shrink-0";
        control.title = label;
        control.setAttribute("aria-label", label);
        const glyph = document.createElement("i");
        glyph.className = `bi ${icon}`;
        glyph.setAttribute("aria-hidden", "true");
        control.appendChild(glyph);
        control.addEventListener("click", action);
        return control;
    }

    function storePreferences(values) {
        preferences = values;
        if (preferenceField) preferenceField.value = JSON.stringify(values);
    }

    function isPreferred(partner, phone) {
        return preferences.some(item => item.agreement_id === agreementId && item.person_id === partner.person_id && item.phone_id === phone.id);
    }

    function render(payload) {
        contactsPayload = payload;
        agreementId = payload.agreement_id;
        if (context?.commission_id) {
            storePreferences(payload.preferred_contact_refs || []);
        } else {
            const available = new Set(payload.partners.flatMap(partner => partner.phones.map(phone => `${agreementId}:${partner.person_id}:${phone.id}`)));
            storePreferences(preferences.filter(item => available.has(`${item.agreement_id}:${item.person_id}:${item.phone_id}`)));
        }
        closeEditor();
        list.replaceChildren();
        for (const partner of payload.partners) {
            const container = document.createElement("div");
            container.className = "border-top mt-2 pt-2";
            const heading = document.createElement("div");
            heading.className = "d-flex justify-content-between align-items-start gap-2";
            const name = document.createElement("span");
            name.className = "fw-semibold text-break";
            name.textContent = partner.name;
            heading.append(name, button(`Rufnummer für ${partner.name} hinzufügen`, "bi-plus-lg", () => edit(partner, null, container)));
            container.appendChild(heading);
            if (!partner.phones.length) {
                const empty = document.createElement("div");
                empty.className = "text-body-secondary";
                empty.textContent = "Keine Rufnummer hinterlegt.";
                container.appendChild(empty);
            }
            for (const phone of partner.phones) {
                const row = document.createElement("div");
                const preferred = isPreferred(partner, phone);
                row.className = `border rounded p-2 mt-2${preferred ? " border-success bg-success-subtle" : ""}`;
                const line = document.createElement("div");
                line.className = "d-flex justify-content-between align-items-start gap-2";
                const value = document.createElement("span");
                value.className = "text-break flex-grow-1";
                value.textContent = `${phone.type_id === 3 ? "Mobil" : "Festnetz"}: ${phone.number}`;
                const favorite = button(preferred ? "Bevorzugung für diesen Auftrag aufheben" : "Für diesen Auftrag bevorzugen",
                    preferred ? "bi-star-fill" : "bi-star", () => togglePreference(partner, phone));
                favorite.dataset.preferredContact = "true";
                favorite.className = `btn btn-sm p-0 flex-shrink-0 ${preferred ? "text-success" : "text-body-secondary"}`;
                favorite.setAttribute("aria-pressed", String(preferred));
                line.append(favorite, value, button(`Rufnummer ${phone.number} für ${partner.name} bearbeiten`, "bi-pencil", () => edit(partner, phone, container)));
                row.appendChild(line);
                if (phone.comment) {
                    const note = document.createElement("div");
                    note.className = "small text-body-secondary text-break mt-1 ps-2 border-start";
                    note.style.whiteSpace = "pre-wrap";
                    note.textContent = `Kommentar: ${phone.comment}`;
                    row.appendChild(note);
                }
                container.appendChild(row);
            }
            list.appendChild(container);
        }
    }

    async function togglePreference(partner, phone) {
        if (saving || selected || refreshRequired) return;
        const preferred = !isPreferred(partner, phone);
        const reference = {agreement_id: agreementId, person_id: partner.person_id, phone_id: phone.id};
        if (!context.commission_id) {
            const values = preferences.filter(item => !(item.agreement_id === agreementId && item.person_id === partner.person_id && item.phone_id === phone.id));
            if (preferred) values.push(reference);
            storePreferences(values);
            render(contactsPayload);
            message("Die bevorzugten Kontakte werden mit diesem Auftrag gespeichert.");
            return;
        }
        const current = generation;
        saving = true;
        updateControls();
        message("Bevorzugter Kontakt wird gespeichert …");
        try {
            const response = await fetch(root.dataset.preferencesUrl, {
                method: "POST", headers: {"Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": root.dataset.csrfToken},
                body: JSON.stringify({...reference, preferred}),
            });
            const payload = await response.json();
            if (current !== generation) return;
            if (!response.ok || !payload.saved || !Array.isArray(payload.partners)) {
                refreshRequired = response.status !== 400 || payload.refresh_required === true;
                throw new Error(payload.message || "Die Auswahl konnte nicht bestätigt werden. Bitte erneut laden.");
            }
            render(payload);
            message("Bevorzugte Kontakte für diesen Auftrag gespeichert.");
        } catch (error) {
            if (current !== generation) return;
            const uncertain = !(error instanceof Error) || ["TypeError", "SyntaxError"].includes(error.name);
            if (uncertain) refreshRequired = true;
            message(uncertain ? "Die Auswahl konnte nicht bestätigt werden. Bitte erneut laden." : error.message, true);
        } finally {
            if (current === generation) { saving = false; updateControls(); }
        }
    }

    async function load(notice = "") {
        if (!context || saving) return;
        const current = ++generation;
        controller?.abort();
        controller = new AbortController();
        closeEditor();
        list.replaceChildren();
        refresh.disabled = true;
        message(notice ? `${notice} Mieterkontakte werden aktualisiert …` : "Mieterkontakte werden geladen …");
        try {
            const response = await fetch(endpoint(), {signal: controller.signal, cache: "no-store", headers: {Accept: "application/json"}});
            const payload = await response.json();
            if (current !== generation) return;
            if (!response.ok || !Array.isArray(payload.partners)) throw new Error(payload.message || "Die Mieterkontakte konnten nicht geladen werden.");
            refreshRequired = false;
            render(payload);
            const details = payload.incomplete ? "Einige Rufnummern konnten nicht sicher auf ihre Gültigkeit geprüft werden und werden nicht angezeigt." : "";
            message([notice, payload.partners.length ? details : "Keine aktuell gültigen Vertragspartner vorhanden."].filter(Boolean).join(" "));
        } catch (error) {
            if (current !== generation || error.name === "AbortError") return;
            refreshRequired = true;
            const details = error instanceof Error && !["TypeError", "SyntaxError"].includes(error.name)
                ? error.message : "Die Mieterkontakte konnten nicht geladen werden.";
            message([notice, details, "Bitte neu laden."].filter(Boolean).join(" "), true);
        } finally {
            if (current === generation) updateControls();
        }
    }

    async function change(method) {
        if (!selected || saving || refreshRequired) return;
        if (method === "DELETE" && !window.confirm(`Rufnummer ${selected.phone.number} wirklich in Wowiport löschen?`)) return;
        const current = generation;
        const data = {person_id: selected.partner.person_id};
        if (selected.phone) Object.assign(data, {phone_id: selected.phone.id, revision: selected.phone.revision});
        if (method !== "DELETE") Object.assign(data, {number: number.value, type_id: Number(type.value), comment: comment.value});
        saving = true;
        updateControls();
        message(method === "DELETE" ? "Rufnummer wird gelöscht …" : "Rufnummer wird gespeichert …");
        let notice = "";
        try {
            const response = await fetch(endpoint(), {
                method, headers: {"Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": root.dataset.csrfToken},
                body: JSON.stringify(data),
            });
            const payload = await response.json();
            if (current !== generation) return;
            if (!response.ok || !payload.saved) {
                refreshRequired = response.status !== 400 || payload.refresh_required === true;
                throw new Error(payload.message || "Die Änderung konnte nicht bestätigt werden. Bitte neu laden und den Stand prüfen.");
            }
            notice = payload.message || (method === "DELETE" ? "Rufnummer gelöscht." : "Rufnummer gespeichert.");
            closeEditor();
        } catch (error) {
            if (current !== generation) return;
            const uncertain = !(error instanceof Error) || ["TypeError", "SyntaxError"].includes(error.name);
            if (uncertain) refreshRequired = true;
            message(uncertain ? "Die Änderung konnte nicht bestätigt werden. Bitte neu laden und den Stand prüfen." : error.message, true);
        } finally {
            if (current === generation) {
                saving = false;
                updateControls();
            }
        }
        if (notice && current === generation) await load(notice);
    }

    function select(item) {
        if ((context?.object_id && context.object_id !== item?.object_id) || item?.object_type !== "license_agreement") storePreferences([]);
        generation += 1;
        controller?.abort();
        saving = false;
        refreshRequired = false;
        closeEditor();
        list.replaceChildren();
        contactsPayload = null;
        agreementId = null;
        context = item?.object_type === "license_agreement" ? {object_id: item.object_id} : null;
        root.classList.toggle("d-none", !context);
        if (context) {
            summary.appendChild(root);
            updateControls();
            load();
        }
    }

    refresh.addEventListener("click", () => load());
    save.addEventListener("click", () => change(selected?.phone ? "PUT" : "POST"));
    remove.addEventListener("click", () => change("DELETE"));
    cancel.addEventListener("click", closeEditor);
    root.addEventListener("keydown", event => {
        if (event.key === "Enter" && ["INPUT", "SELECT"].includes(event.target.tagName)) event.preventDefault();
    });
    summary?.addEventListener("commission-object-selected", event => select(event.detail));
    if (context) {
        root.classList.remove("d-none");
        load();
    }
});
