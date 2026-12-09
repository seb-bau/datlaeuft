document.addEventListener("DOMContentLoaded", () => {
    const start = document.getElementById("coordinate-start");
    if (!start) return;
    const stop = document.getElementById("coordinate-stop");
    const progress = document.getElementById("coordinate-progress");
    const status = document.getElementById("coordinate-status");
    const error = document.getElementById("coordinate-error");
    const token = document.getElementById("coordinate-csrf").value;
    const rows = [...document.querySelectorAll("[data-coordinate-url]")];
    const requestInterval = Math.max(0, Number(start.dataset.requestInterval) || 0);
    let cursor = 0;
    let updated = 0;
    let unresolved = 0;
    let skipped = 0;
    let running = false;
    let stopRequested = false;

    stop.addEventListener("click", () => {
        stopRequested = true;
        stop.disabled = true;
        status.textContent = "Die laufende Ermittlung wird noch abgeschlossen. Danach wird angehalten.";
    });

    start.addEventListener("click", async () => {
        if (running || cursor >= rows.length) return;
        running = true;
        stopRequested = false;
        start.disabled = true;
        stop.disabled = false;
        error.classList.add("d-none");
        try {
            while (cursor < rows.length && !stopRequested) {
                const row = rows[cursor];
                const resultCell = row.querySelector("[data-coordinate-result]");
                resultCell.textContent = "Position wird ermittelt …";
                const controller = new AbortController();
                const timeout = setTimeout(() => controller.abort(), 30000);
                let result;
                try {
                    const response = await fetch(row.dataset.coordinateUrl, {
                        method: "POST",
                        headers: {"X-CSRFToken": token, "Accept": "application/json"},
                        body: new URLSearchParams({revision: row.dataset.revision}),
                        signal: controller.signal,
                        credentials: "same-origin",
                    });
                    try { result = await response.json(); } catch { result = {}; }
                    if (!response.ok) {
                        throw new Error(result.message || "Die Ermittlung konnte nicht abgeschlossen werden. Bitte Anmeldung und Verbindung prüfen und anschließend fortsetzen.");
                    }
                    if (!["updated", "unresolved", "skipped"].includes(result.status)) {
                        throw new Error("Der Server hat kein eindeutiges Ergebnis geliefert. Bitte die Ermittlung erneut versuchen.");
                    }
                } finally {
                    clearTimeout(timeout);
                }
                resultCell.textContent = result.message;
                if (Number.isFinite(result.latitude) && Number.isFinite(result.longitude)) {
                    row.querySelector("[data-coordinate-value]").textContent = `${result.latitude.toFixed(6)} / ${result.longitude.toFixed(6)}`;
                }
                if (result.status === "updated") updated += 1;
                else if (result.status === "unresolved") unresolved += 1;
                else skipped += 1;
                cursor += 1;
                progress.value = cursor;
                status.textContent = `${cursor} von ${rows.length} bearbeitet · ${updated} ergänzt · ${unresolved} offen · ${skipped} beibehalten`;
                if (result.source === "geoapify" && cursor < rows.length && !stopRequested) {
                    await new Promise(resolve => setTimeout(resolve, requestInterval));
                }
            }
        } catch (failure) {
            rows[cursor].querySelector("[data-coordinate-result]").textContent = "Unterbrochen; kann erneut versucht werden.";
            error.textContent = failure.name === "AbortError"
                ? "Die Antwort dauert zu lange. Bereits gespeicherte Ergebnisse bleiben erhalten. Bitte später fortsetzen."
                : `${failure.message} Bereits gespeicherte Ergebnisse bleiben erhalten.`;
            error.classList.remove("d-none");
        } finally {
            running = false;
            start.disabled = cursor >= rows.length;
            start.textContent = cursor >= rows.length ? "Ermittlung abgeschlossen" : "Ermittlung fortsetzen";
            stop.disabled = true;
            if (stopRequested && cursor < rows.length) {
                status.textContent = `Nach ${cursor} von ${rows.length} Spielplätzen angehalten. Bereits gespeicherte Ergebnisse bleiben erhalten.`;
            }
        }
    });
});
