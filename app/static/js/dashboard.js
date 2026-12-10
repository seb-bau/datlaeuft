document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("dashboardSettingsForm");
    if (!form) return;
    let resetting = false;
    for (const tile of form.querySelectorAll("[data-dashboard-tile]")) {
        const scope = tile.querySelector("[data-dashboard-scope]");
        const users = tile.querySelector("[data-dashboard-users]");
        if (!scope || !users) continue;
        let previousScope = scope.value;
        const update = () => {
            users.hidden = scope.value !== "selected";
            if (!resetting && scope.value === "selected" && previousScope !== "selected") {
                const currentUser = users.querySelector("[data-dashboard-current-user]");
                if (currentUser) currentUser.checked = true;
            }
            previousScope = scope.value;
        };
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
        resetting = true;
        form.reset();
        for (const scope of form.querySelectorAll("[data-dashboard-scope]")) scope.dispatchEvent(new Event("change"));
        resetting = false;
    });
});
