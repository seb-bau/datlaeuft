document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("dashboardSettingsForm");
    if (!form) return;
    for (const tile of form.querySelectorAll("[data-dashboard-tile]")) {
        const scope = tile.querySelector("[data-dashboard-scope]");
        const users = tile.querySelector("[data-dashboard-users]");
        if (!scope || !users) continue;
        const update = () => { users.hidden = scope.value !== "selected"; };
        scope.addEventListener("change", update);
        update();
    }
    form.addEventListener("submit", event => {
        if (event.submitter?.value === "reset") return;
        for (const tile of form.querySelectorAll("[data-dashboard-tile]")) {
            const scope = tile.querySelector("[data-dashboard-scope]");
            if (scope?.value === "selected" && !tile.querySelector("[data-dashboard-users] input:checked")) {
                event.preventDefault();
                scope.setCustomValidity("Bitte mindestens einen Benutzer auswählen.");
                scope.reportValidity();
                scope.setCustomValidity("");
                break;
            }
        }
    });
    const modal = document.getElementById("dashboardSettings");
    if (modal.dataset.open === "true") bootstrap.Modal.getOrCreateInstance(modal).show();
    modal.addEventListener("hidden.bs.modal", () => {
        form.reset();
        for (const scope of form.querySelectorAll("[data-dashboard-scope]")) scope.dispatchEvent(new Event("change"));
    });
});
