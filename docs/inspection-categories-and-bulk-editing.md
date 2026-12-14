# Prüfkategorien und Massenänderungen

Vor dem Backend-Start die Migration `3b7e9f1a5c62` ausführen. Bestehende Kategorien bleiben erhalten und verwenden zunächst das Platzhaltersymbol.

Unter Prüfungen → Prüfdetailpläne → Kategorien verwalten können berechtigte Verwalter ein Bild je Kategorie hochladen, ersetzen oder entfernen. PNG, JPEG und WebP bis 1 MB und 16 Megapixel werden in ein PNG mit maximal 256 × 256 Pixeln umgewandelt. Ohne eigenes Bild erscheint ein Ordnersymbol.

Die authentifizierte API liefert `GET /api/safety-inspections/categories` sowie `GET /api/safety-inspections/categories/{id}/icon`. Der Symbolabruf liefert ein PNG oder HTTP 204 für das Platzhaltersymbol. HTTP 404 kennzeichnet eine unbekannte Kategorie. Symbole werden in WattNu einmal pro Kategorie und Benutzer/Backend dauerhaft gespeichert. Änderungen werden dort bewusst erst über Einstellungen → Prüfungen → Kategorie-Symbole neu einlesen übernommen.

Unter **Prüfdetailpläne → Massenänderung** lassen sich Kategorie, tatsächliche Prüfzeit und Zeitpauschale für mehrere Detailpläne und Prüfbausteine ändern. „Alle sichtbaren Zeilen auswählen“ berücksichtigt die Suche nach Name oder Kategorie. Bereits ausgewählte ausgeblendete Zeilen bleiben ausgewählt und zählen zur Gesamtzahl.

## Zeitpauschalen ändern

1. Die gewünschten Zeilen auswählen. Die Spalte „Zeitpauschale“ zeigt die bisher gespeicherten Minuten.
2. Unter „Zeitpauschale (Minuten)“ einen gemeinsamen Wert eingeben. Das Feld kann leer bleiben, wenn nur einzelne Zeilen geändert werden sollen.
3. Bei Bedarf unter „Neu (Min.)“ einen eigenen Wert eintragen. Dieser hat für die jeweilige Zeile Vorrang. Mit `0` lässt sich die Pauschale entfernen. Sind beide Felder leer, bleibt die bisherige Pauschale erhalten.
4. Die Anzahl der ausgewählten Zeilen prüfen und die Änderungen übernehmen.

Bei aktivierter tatsächlicher Prüfzeit werden die erfassten Minuten gebucht. Die gespeicherte Pauschale kommt erst zum Einsatz, wenn die tatsächliche Prüfzeit deaktiviert ist. Die Einstellungen gelten für alle Versionen eines Detailplans und auch für offene Prüfaufträge. Veröffentlichte Prüfinhalte und bereits gebuchte Zeiten bleiben erhalten.

Der Server prüft die vollständige Auswahl und alle Änderungswerte vor dem Speichern. Änderungen und Audit-Einträge werden gemeinsam in einer Transaktion gespeichert. Pro geändertem Detailplan werden Benutzer, vorherige und neue Werte protokolliert. Die Berechtigung entspricht der Einzelbearbeitung.
