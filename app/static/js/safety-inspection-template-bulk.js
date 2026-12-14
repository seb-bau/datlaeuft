document.addEventListener("DOMContentLoaded", () => {
    const table = document.getElementById("bulk-templates");
    const search = document.getElementById("bulk-search");
    const selectVisible = document.getElementById("bulk-select-visible");
    const count = document.getElementById("bulk-selection-count");
    const allowance = document.getElementById("bulk-time_allowance_minutes");
    const rows = [...table.tBodies[0].rows].map(row => ({
        row,
        checkbox: row.querySelector('[name="template_ids"]'),
        minutes: row.querySelector('input[type="number"]'),
    }));
    const updateSelection = () => {
        const selected = rows.filter(({checkbox}) => checkbox.checked).length;
        const visible = rows.filter(({row}) => !row.hidden);
        const visibleSelected = visible.filter(({checkbox}) => checkbox.checked).length;
        rows.forEach(({checkbox, minutes}) => {
            minutes.disabled = !checkbox.checked;
            minutes.classList.toggle("bg-body-secondary", minutes.disabled);
            minutes.placeholder = checkbox.checked ? (allowance.value || "Unverändert") : "";
        });
        count.textContent = `${selected} von ${rows.length} Prüfdetailplänen ausgewählt`;
        selectVisible.checked = visible.length > 0 && visibleSelected === visible.length;
        selectVisible.indeterminate = visibleSelected > 0 && visibleSelected < visible.length;
    };
    const filterRows = () => {
        const term = search.value.trim().toLocaleLowerCase("de");
        rows.forEach(({row}) => { row.hidden = !row.dataset.search.toLocaleLowerCase("de").includes(term); });
        updateSelection();
    };
    search.addEventListener("input", filterRows);
    selectVisible.addEventListener("change", () => {
        rows.forEach(({row, checkbox}) => {
            if (!row.hidden) checkbox.checked = selectVisible.checked;
        });
        updateSelection();
    });
    table.addEventListener("invalid", event => {
        if (event.target.closest("tr").hidden) {
            search.value = "";
            filterRows();
        }
    }, true);
    allowance.addEventListener("input", updateSelection);
    table.addEventListener("change", updateSelection);
    updateSelection();
});
