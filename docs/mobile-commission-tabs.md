# Reihenfolge der Auftragsreiter in WattNu

Unter **Einstellungen → Mobile App → Reihenfolge der Auftragsreiter in der App** können Administratoren die Reiter mit den Auf-/Ab-Buttons verschieben und die Einstellungen speichern. Die Vorgabe gilt für alle Nutzer dieses Backends.

Standard: **Auftrag → Zeit → Infos → Fotos → Lager → Verlauf**. Alle sechs Reiter bleiben verfügbar; ausgeblendet wird keiner. Eine geänderte Reihenfolge wirkt in der aktualisierten App beim nächsten Laden ihrer Konfiguration, etwa beim Start oder beim erneuten Aktivieren. Der aktuell geöffnete Reiter bleibt ausgewählt. Die zuletzt geladene Einstellung bleibt in einer angemeldeten App auch nach einem Neustart offline verfügbar.

Die Einstellung `mobile.commission_detail_tab_order` wird in der vorhandenen Einstellungstabelle gespeichert. Eine Datenbankmigration ist nicht nötig. `GET /api/mobile/config` liefert sie als `commission_detail_tab_order`, beispielsweise:

```json
["order", "time", "infos", "photos", "materials", "history"]
```

Gespeichert werden ausschließlich vollständige Permutationen dieser sechs IDs. Doppelte, fehlende oder unbekannte IDs sowie falsche Datentypen führen beim Speichern zu einer Fehlermeldung; die gesamte Einstellungsänderung wird zurückgerollt. Bei bereits beschädigten gespeicherten Werten liefert das Backend die Standardreihenfolge. Ein fehlendes Formularfeld überschreibt vorhandene Einstellungen nicht.

Die Übertragung nutzt den bestehenden Konfigurationsabruf und Offline-Speicher. Es gibt keinen weiteren Endpunkt und keinen zusätzlichen Abruf beim Tabwechsel, lediglich das zusätzliche Feld und eine kleine Einstellungsabfrage pro Konfigurationsabruf. Alte App-Versionen ignorieren das Feld. Die aktualisierte App funktioniert mit älteren Backends in der neuen Standardreihenfolge.
