# Prüfkategorien und Massenänderungen

Vor dem Backend-Start die Migration `3b7e9f1a5c62` ausführen. Bestehende Kategorien bleiben erhalten und verwenden zunächst das Platzhaltersymbol.

Unter Prüfungen → Prüfdetailpläne → Kategorien verwalten können berechtigte Verwalter ein Bild je Kategorie hochladen, ersetzen oder entfernen. PNG, JPEG und WebP bis 1 MB und 16 Megapixel werden in ein PNG mit maximal 256 × 256 Pixeln umgewandelt. Ohne eigenes Bild erscheint ein Ordnersymbol.

Die authentifizierte API liefert `GET /api/safety-inspections/categories` sowie `GET /api/safety-inspections/categories/{id}/icon`. Der Symbolabruf liefert ein PNG oder HTTP 204 für das Platzhaltersymbol. HTTP 404 kennzeichnet eine unbekannte Kategorie. Symbole werden in WattNu einmal pro Kategorie und Benutzer/Backend dauerhaft gespeichert. Änderungen werden dort bewusst erst über Einstellungen → Prüfungen → Kategorie-Symbole neu einlesen übernommen.

Prüfdetailpläne → Massenänderung zeigt eine durchsuchbare Auswahl aller Detailpläne und Prüfbausteine. „Alle sichtbaren Zeilen auswählen“ berücksichtigt die Suche; bereits ausgewählte ausgeblendete Zeilen bleiben ausgewählt und werden in der Anzahl mitgezählt. Pro Feld bedeutet „Unverändert“, dass die bisherige Einstellung erhalten bleibt. Zunächst können Kategorie und tatsächliche Prüfzeit geändert werden. Weitere Felder werden zentral in `_template_bulk_fields` mit validierten Auswahlwerten ergänzt.

Der Server prüft die vollständige Auswahl und alle Änderungswerte vor dem Speichern. Änderungen und Audit-Einträge werden gemeinsam in einer Transaktion gespeichert. Pro geändertem Detailplan werden Benutzer, vorherige und neue Werte protokolliert. Die Berechtigung entspricht der Einzelbearbeitung. Veröffentlichte Prüfinhalte, Zeitpauschalen und bereits gebuchte Zeiten bleiben erhalten; die Vorgaben für Kategorie und tatsächliche Prüfzeit gelten wie bei der Einzelbearbeitung auch für bestehende offene Prüfaufträge.
