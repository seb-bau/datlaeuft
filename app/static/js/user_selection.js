document.addEventListener("DOMContentLoaded", () => {
    for (const filter of document.querySelectorAll("[data-user-selection]")) {
        const summary = filter.querySelector("summary");
        const checkboxes = Array.from(filter.querySelectorAll('input[type="checkbox"]'));
        const update = () => {
            const names = checkboxes.filter(input => input.checked).map(input => input.closest("label").querySelector("span").textContent.trim());
            summary.textContent = names.length === 1 ? names[0] : `${names.length} Benutzer ausgewählt`;
            summary.title = names.join(", ");
        };
        filter.addEventListener("change", event => {
            if (event.target.checked) {
                for (const input of checkboxes) {
                    if (input !== event.target && (input.value === "all" || event.target.value === "all")) input.checked = false;
                }
            }
            update();
        });
        filter.addEventListener("keydown", event => {
            if (event.key === "Escape") { filter.open = false; summary.focus(); }
        });
        document.addEventListener("click", event => {
            if (!filter.contains(event.target)) filter.open = false;
        });
        update();
    }
});
