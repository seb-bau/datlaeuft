document.addEventListener("DOMContentLoaded", () => {
  const byId = id => document.getElementById(id);
  const form = byId("groupForm");
  const level = byId("objectLevel");
  const labels = JSON.parse(byId("levelLabels").textContent);
  const names = {
    economic_unit: ["Wirtschaftseinheit", "Wirtschaftseinheiten"],
    building: ["Gebäude", "Gebäude"],
    use_unit: ["Nutzungseinheit", "Nutzungseinheiten"]
  };
  const initial = JSON.parse(byId("initialObjects").textContent);
  const objects = new Map(initial.map(item => [item.object_erp_id, item]));
  const picker = byId("objectPicker");
  const mode = byId("pickerMode");
  const occupancy = byId("occupancy");
  const usage = byId("usageType");
  const remove = byId("removeObjects");
  const add = byId("addObjects");
  let cleared = false;
  let candidates = [];
  let importing = false;
  let pendingRequest;

  function selectionTable(id, onSelection) {
    const table = byId(id);
    const api = window.DataTable?.isDataTable(table) ? new DataTable.Api(table) : null;
    const all = table.tHead.querySelector("input[type=checkbox]");
    const selected = new Set();
    const filteredRows = () => api
      ? Array.from(api.rows({search: "applied", page: "all"}).nodes())
      : Array.from(table.tBodies[0].rows);

    function updateHeader() {
      const rows = filteredRows();
      const count = rows.filter(row => selected.has(row)).length;
      all.disabled = !rows.length;
      all.checked = count > 0 && count === rows.length;
      all.indeterminate = count > 0 && count < rows.length;
    }

    function select(row, checked) {
      row.querySelector("input").checked = checked;
      row.classList.toggle("table-primary", checked);
      if (checked) selected.add(row);
      else selected.delete(row);
    }

    function reset(rows) {
      selected.clear();
      if (api) {
        api.search("").columns().search("");
        table.tHead.querySelectorAll("input[type=search]").forEach(input => { input.value = ""; });
        api.clear().rows.add(rows).draw();
      } else {
        table.tBodies[0].replaceChildren(...rows);
      }
      updateHeader();
      onSelection([]);
    }

    function items() {
      return Array.from(selected).flatMap(row => row.objects);
    }

    api?.on("draw", updateHeader);
    all.addEventListener("change", () => {
      filteredRows().forEach(row => select(row, all.checked));
      updateHeader();
      onSelection(items());
    });
    table.tBodies[0].addEventListener("change", event => {
      if (!event.target.matches("input[type=checkbox]")) return;
      select(event.target.closest("tr"), event.target.checked);
      updateHeader();
      onSelection(items());
    });
    return {reset, items};
  }

  function createRow(items, values, description) {
    const row = document.createElement("tr");
    row.objects = items;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.className = "form-check-input";
    input.setAttribute("aria-label", description + " auswählen");
    row.insertCell().append(input);
    for (const value of values) row.insertCell().textContent = value || "–";
    return row;
  }

  function address(item) {
    return [item.address, item.location].filter(Boolean).join(" · ");
  }

  const targets = selectionTable("targetTable", items => {
    remove.disabled = !items.length || importing;
    remove.textContent = items.length ? `Auswahl entfernen (${items.length})` : "Auswahl entfernen";
  });

  function updateForm() {
    const locked = objects.size > 0;
    level.disabled = locked || importing;
    byId("lockedLevel").disabled = !level.disabled;
    byId("lockedLevel").value = level.value;
    byId("levelHelp").hidden = !locked;
    byId("openPicker").disabled = !level.value || importing;
    byId("objectImportButton").disabled = !level.value || importing;
    byId("clearObjects").disabled = !locked || importing;
    remove.disabled = !targets.items().length || importing;
    byId("objectHelp").textContent = level.value
      ? "Die Liste ändert sich nur durch Hinzufügen oder Entfernen. Ein Wechsel der Belegung hat keinen Einfluss."
      : "Bitte zuerst die Prüfebene in den Grunddaten auswählen.";
    byId("targetsJson").value = JSON.stringify({level: level.value, ids: [...objects.keys()], cleared});
  }

  function renderObjects(message = "") {
    const items = [...objects.values()];
    const missing = items.filter(item => item.unavailable).length;
    byId("objectCount").textContent = items.length;
    byId("objectState").textContent = message;
    byId("unavailableObjects").hidden = !missing;
    byId("unavailableObjects").textContent =
      `Nicht verfügbare Prüfobjekte (${missing}) bleiben in der Liste und erhalten derzeit keine neuen Prüfaufträge.`;
    targets.reset(items.map(item => {
      const row = createRow([item], [
        labels[item.object_type], item.id_num, item.object_erp_id, item.economic_unit, item.building,
        item.unavailable ? "Nicht verfügbar" : address(item)
      ], labels[item.object_type] + " " + (item.id_num || item.object_erp_id));
      if (item.unavailable) row.classList.add("table-warning");
      return row;
    }));
    updateForm();
  }

  function removeItems(items) {
    if (!items.length || !window.confirm(
      `${items.length} von ${objects.size} Prüfobjekten aus der Liste entfernen? Bestehende Prüfaufträge bleiben erhalten.`
    )) return;
    items.forEach(item => objects.delete(item.object_erp_id));
    if (!objects.size) cleared = true;
    renderObjects("Auswahl geändert. Bitte die Prüfgruppe speichern.");
  }

  function addItems(items, replace = false) {
    if (replace) objects.clear();
    const before = objects.size;
    items.forEach(item => objects.set(item.object_erp_id, item));
    const count = objects.size - before;
    renderObjects(`${count} ${count === 1 ? "Prüfobjekt" : "Prüfobjekte"} übernommen. Bitte die Prüfgruppe speichern.`);
  }

  function updateAdd(items) {
    const count = items.length;
    const units = level.value === "use_unit" && items.length && items.every(item => item.usage_type === "Wohnung")
      ? ["Wohnung", "Wohnungen"] : names[level.value];
    const name = units?.[count === 1 ? 0 : 1] || "Objekte";
    add.textContent = `${count} ${name} hinzufügen`;
    add.disabled = !count;
  }

  const choices = selectionTable("candidateTable", updateAdd);

  function choiceRows(items) {
    if (mode.value === "individual") {
      return items.map(item => createRow([item], [
        item.id_num, item.object_erp_id, item.economic_unit, item.building,
        [address(item), item.usage_type].filter(Boolean).join(" · "), 1
      ], item.id_num || String(item.object_erp_id)));
    }
    const buildings = mode.value === "building";
    const groups = new Map();
    for (const item of items) {
      const key = buildings ? item.building_id : item.economic_unit_id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    return Array.from(groups, ([id, members]) => {
      const first = members[0];
      const label = buildings ? first.building : first.economic_unit;
      return createRow(members, [
        label, id, first.economic_unit, buildings ? first.building : "",
        buildings ? first.building_address : "", members.length
      ], label || String(id));
    });
  }

  function availableItems() {
    return candidates.filter(item =>
      (!usage.value || item.usage_type === usage.value)
      && (occupancy.value === "all" || item.occupied === (occupancy.value === "occupied"))
    );
  }

  function renderChoices() {
    const items = availableItems();
    const entireStock = mode.value === "all";
    byId("pickerResults").hidden = entireStock;
    byId("pickerState").textContent = entireStock
      ? `Verfügbare Prüfobjekte für diese Auswahl: ${items.length}`
      : "Mit dem Häkchen in der Kopfzeile alle gefilterten Treffer auf allen Seiten auswählen.";
    choices.reset(entireStock ? [] : choiceRows(items));
    if (entireStock) updateAdd(items);
  }

  async function openPicker() {
    const current = level.value;
    const plural = names[current][1];
    mode.replaceChildren(new Option("Einzelne " + plural, "individual"));
    if (current === "use_unit") mode.add(new Option("Alle Nutzungseinheiten je Gebäude", "building"));
    if (current !== "economic_unit") mode.add(new Option(`Alle ${plural} je Wirtschaftseinheit`, "economic_unit"));
    mode.add(new Option("Gesamter Bestand", "all"));
    byId("occupancyFilter").hidden = byId("usageFilter").hidden = current !== "use_unit";
    occupancy.value = "all";
    usage.replaceChildren(new Option("Alle Nutzungsarten", ""));
    mode.disabled = occupancy.disabled = usage.disabled = true;
    byId("pickerResults").hidden = true;
    byId("pickerState").textContent = "Verfügbare Objekte werden geladen …";
    updateAdd([]);
    bootstrap.Modal.getOrCreateInstance(picker).show();
    pendingRequest = new AbortController();
    try {
      const response = await fetch(picker.dataset.url + "?object_level=" + current, {signal: pendingRequest.signal});
      if (!response.ok) throw new Error();
      const payload = await response.json();
      candidates = payload.items.filter(item => !objects.has(item.object_erp_id));
      const types = [...new Set(candidates.map(item => item.usage_type).filter(Boolean))].sort();
      types.forEach(type => usage.add(new Option(type, type)));
      usage.disabled = !types.length;
      mode.disabled = occupancy.disabled = false;
      renderChoices();
    } catch (error) {
      if (error.name !== "AbortError") byId("pickerState").textContent = "Die Objekte konnten nicht geladen werden.";
    }
  }

  async function importObjects() {
    const state = byId("objectImportState");
    const file = byId("objectImportFile").files[0];
    if (!file || file.size > 5 * 1024 * 1024) {
      state.textContent = "Bitte eine Datei mit maximal 5 MB auswählen.";
      return;
    }
    const replace = byId("objectImportMode").value === "replace";
    const data = new FormData();
    data.append("file", file);
    data.append("object_level", level.value);
    data.append("csrf_token", form.elements.csrf_token.value);
    importing = true;
    updateForm();
    state.textContent = "Datei wird geprüft …";
    try {
      const response = await fetch(byId("groupObjects").dataset.importUrl, {method: "POST", body: data});
      const result = await response.json();
      if (!response.ok) {
        state.textContent = result.error || "Die Datei konnte nicht importiert werden.";
        return;
      }
      const count = result.items.filter(item => replace || !objects.has(item.object_erp_id)).length;
      const question = replace
        ? `Die gesamte Liste (${objects.size} Prüfobjekte) durch ${count} Prüfobjekte ersetzen?`
        : `${count} ${count === 1 ? "neues Prüfobjekt" : "neue Prüfobjekte"} hinzufügen?`;
      if (!count || !window.confirm(question)) {
        state.textContent = count ? "Import abgebrochen." : "Alle Prüfobjekte sind bereits enthalten.";
        return;
      }
      addItems(result.items, replace);
      state.textContent = `${count} ${count === 1 ? "Prüfobjekt" : "Prüfobjekte"} importiert. Doppelte Einträge werden nur einmal übernommen.`;
    } catch {
      state.textContent = "Die Datei konnte nicht importiert werden.";
    } finally {
      importing = false;
      updateForm();
    }
  }

  level.addEventListener("change", updateForm);
  remove.addEventListener("click", () => removeItems(targets.items()));
  byId("clearObjects").addEventListener("click", () => removeItems([...objects.values()]));
  byId("openPicker").addEventListener("click", openPicker);
  mode.addEventListener("change", renderChoices);
  occupancy.addEventListener("change", renderChoices);
  usage.addEventListener("change", renderChoices);
  picker.addEventListener("hidden.bs.modal", () => {
    pendingRequest?.abort();
    candidates = [];
    choices.reset([]);
  });
  add.addEventListener("click", () => {
    addItems(mode.value === "all" ? availableItems() : choices.items());
    bootstrap.Modal.getInstance(picker).hide();
  });
  byId("objectImportButton").addEventListener("click", importObjects);
  form.addEventListener("submit", event => {
    if (importing) {
      event.preventDefault();
      byId("objectState").textContent = "Bitte warten, bis der Import abgeschlossen ist.";
    }
  });
  byId("generateGroupForm")?.addEventListener("submit", event => {
    if ((importing || byId("objectState").textContent) && !window.confirm(
      "Die Erzeugung verwendet die zuletzt gespeicherte Objektliste. Trotzdem fortfahren?"
    )) event.preventDefault();
  });
  renderObjects();
});
