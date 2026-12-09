document.addEventListener("DOMContentLoaded", () => {
    const table = document.getElementById("bulk-templates");
    const search = document.getElementById("bulk-search");
    const selectVisible = document.getElementById("bulk-select-visible");
    const count = document.getElementById("bulk-selection-count");
    const rows = [...table.tBodies[0].rows];
    const updateSelection = () => {
        const selected = rows.filter(row => row.querySelector("input").checked).length;
        const visible = rows.filter(row => !row.hidden);
        const visibleSelected = visible.filter(row => row.querySelector("input").checked).length;
        count.textContent = `${selected} von ${rows.length} Prüfdetailplänen ausgewählt`;
        selectVisible.checked = visible.length > 0 && visibleSelected === visible.length;
        selectVisible.indeterminate = visibleSelected > 0 && visibleSelected < visible.length;
    };
    search.addEventListener("input", () => {
        const term = search.value.trim().toLocaleLowerCase("de");
        rows.forEach(row => { row.hidden = !row.textContent.toLocaleLowerCase("de").includes(term); });
        updateSelection();
    });
    selectVisible.addEventListener("change", () => {
        rows.filter(row => !row.hidden).forEach(row => { row.querySelector("input").checked = selectVisible.checked; });
        updateSelection();
    });
    table.addEventListener("change", updateSelection);
    updateSelection();
});
