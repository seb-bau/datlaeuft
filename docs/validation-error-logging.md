# Validierungsfehler und administrative Fehlerprotokolle

Erwartete Validierungen werden dem Benutzer weiterhin als Fehlermeldung im Formular oder als API-Antwort angezeigt. Sie erzeugen keinen administrativen Fehler- oder Warnungseintrag. Ein fehlgeschlagener Vorgang wird weiterhin zurückgerollt.

| Bereich | Erwartete Validierungen | Behandlung |
| --- | --- | --- |
| Angebotsfreigabe | Fehlendes Gewerk, fehlende Positionen oder Empfängerangaben, ungültige Datumsangaben, bereits freigegebenes Angebot | `OfferValidationError`, sichtbare Fehlermeldung ohne administrativen Logeintrag |
| Rechnungsfreigabe | Fehlende Positionen, Empfänger- oder Leistungsdaten, ungültige Mengen oder Steuersätze, unvollständige Zahlungsdaten, bereits festgeschriebene Rechnung | `InvoiceValidationError`, sichtbare Fehlermeldung ohne administrativen Logeintrag |
| Rechnungsstornierung | Fehlender Stornogrund, ungeeigneter Rechnungsstatus oder bereits vorhandene Stornorechnung | `InvoiceValidationError`, sichtbare Fehlermeldung ohne administrativen Logeintrag |
| Prüfprotokolle | Noch nicht abgeschlossene Prüfung, fehlende Korrekturbegründung für eine neue Protokollversion | `SafetyInspectionValidationError`, sichtbare Fehlermeldung; die Online- und Offline-API antwortet mit HTTP 409 |
| Entwurfsformulare bei Freigabe | Fehlerhafte Eingaben in den aktuell übermittelten Feldern und Positionen | `ValueError` wird ausschließlich beim Übernehmen dieser Formulareingaben als Validierungsfehler eingeordnet |
| Vorschauen, Anschreiben, Mieterbelastung und PDF-Anhang-Upload | Bereits separat behandelte fehlerhafte Eingaben | Die vorhandenen Formular- und HTTP-400-Antworten bleiben erhalten |

Die spezifischen Validierungsfehler erben von den vorhandenen fachlichen Fehlertypen. Bestehende Aufrufer können diese weiterhin abfangen. Hintergrundverarbeitung und administrative Fehlerprotokolle werden nicht durch einen globalen Logging-Filter verändert.

Fehler bei der Nummernvergabe oder ihrer Konfiguration, PDF-Erzeugung, Speicherung, Archivierung sowie Datenbankfehler bleiben administrative Fehler mit Stacktrace. Ein `ValueError` aus der Dokumenterzeugung wird nicht pauschal als Benutzereingabe behandelt. Auch beschädigte Verknüpfungen zu nicht mehr vorhandenen Aufträgen bleiben administrative Fehler.

Die Regressionstests prüfen sowohl das Ausbleiben administrativer Logs bei erwarteten Validierungen als auch das Fortbestehen der Fehlerprotokollierung bei technischen Fehlern. Zusätzlich werden sichtbare Fehlermeldungen, unveränderte Dokumentnummern und Transaktions-Rollbacks geprüft.
