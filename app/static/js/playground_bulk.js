(() => {
    const form = document.getElementById('bulk-plans');
    const preview = document.getElementById('vorschau');
    function updateSelection() {
        const all = form.elements.scope.value === 'all';
        for (const site of form.querySelectorAll('[name="playground_ids"]')) {
            site.disabled = all;
        }
        for (const kind of form.querySelectorAll('[name="kinds"]')) {
            const panel = kind.closest('fieldset');
            panel.disabled = !kind.checked;
            for (const field of panel.querySelectorAll('[data-required]')) {
                field.required = kind.checked;
            }
        }
    }
    form.addEventListener('change', () => {
        updateSelection();
        if (preview) {
            preview.hidden = true;
            document.getElementById('refresh-preview').hidden = false;
        }
    });
    updateSelection();
})();
