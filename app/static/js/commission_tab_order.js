document.querySelectorAll("[data-commission-tab-order]").forEach(root => {
    const list = root.querySelector("[data-tab-order-list]");
    const input = root.querySelector("[data-tab-order-value]");
    const status = root.querySelector("[data-tab-order-status]");

    function synchronize() {
        const rows = Array.from(list.children);
        input.value = JSON.stringify(rows.map(row => row.dataset.tabId));
        rows.forEach((row, index) => {
            row.querySelector('[data-tab-order-move="up"]').disabled = index === 0;
            row.querySelector('[data-tab-order-move="down"]').disabled = index === rows.length - 1;
        });
    }

    root.addEventListener("click", event => {
        const button = event.target.closest("[data-tab-order-move]");
        if (!button || !root.contains(button) || button.disabled) return;
        const row = button.closest("[data-tab-id]");
        const movingUp = button.dataset.tabOrderMove === "up";
        const neighbor = movingUp ? row.previousElementSibling : row.nextElementSibling;
        if (!neighbor) return;
        list.insertBefore(movingUp ? row : neighbor, movingUp ? neighbor : row);
        synchronize();
        const position = Array.from(list.children).indexOf(row) + 1;
        status.textContent = `${row.querySelector("[data-tab-title]").textContent}: Position ${position} von ${list.children.length}.`;
        const focusButton = button.disabled
            ? row.querySelector(`[data-tab-order-move="${movingUp ? "down" : "up"}"]`)
            : button;
        focusButton.focus();
    });

    synchronize();
});
