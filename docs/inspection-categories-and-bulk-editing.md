# Prüfkategorien und Massenänderungen

Vor dem Start des aktualisierten Backends mit `flask db upgrade` die Migrationen bis einschließlich `ce3127f48b06` einspielen. Bei allen bisherigen Detailplänen und Prüfbausteinen bleibt die Begründung für „Nicht vorhanden“ Pflicht, sofern die Bewertung zugelassen ist. Bestehende Sperren, Ausnahmen und Prüfaufträge bleiben erhalten. Die Migration `ab47c3d95e22` ergänzt die objektbezogenen Zeitzuschläge. Bestehende Zeitbuchungen bleiben unverändert.

Die Migration `3b7e9f1a5c62` erhält bestehende Kategorien. Sie verwenden zunächst das Platzhaltersymbol.

Unter Prüfungen → Prüfdetailpläne → Kategorien verwalten können berechtigte Verwalter ein Bild je Kategorie hochladen, ersetzen oder entfernen. PNG, JPEG und WebP bis 1 MB und 16 Megapixel werden in ein PNG mit maximal 256 × 256 Pixeln umgewandelt. Ohne eigenes Bild erscheint ein Ordnersymbol.

Die authentifizierte API liefert `GET /api/safety-inspections/categories` sowie `GET /api/safety-inspections/categories/{id}/icon`. Der Symbolabruf liefert ein PNG oder HTTP 204 für das Platzhaltersymbol. HTTP 404 kennzeichnet eine unbekannte Kategorie. Symbole werden in WattNu einmal pro Kategorie und Benutzer/Backend dauerhaft gespeichert. Änderungen werden dort bewusst erst über Einstellungen → Prüfungen → Kategorie-Symbole neu einlesen übernommen.

Unter **Prüfdetailpläne → Massenänderung** lassen sich Kategorie, Zeitabfrage in älteren App-Versionen, Zeitpauschale und die Vorgabe für „Nicht vorhanden“ für mehrere Detailpläne und Prüfbausteine ändern. „Alle sichtbaren Zeilen auswählen“ berücksichtigt die Suche nach Name oder Kategorie. Bereits ausgewählte ausgeblendete Zeilen bleiben ausgewählt und zählen zur Gesamtzahl.

## Prüflauf manuell starten

Unter **Verkehrssicherung → Übersicht** können Administratoren und Personen mit Verwaltungsrechten für die Verkehrssicherung über **Prüflauf jetzt ausführen** den vollständigen Nachtlauf starten. Der Lauf entspricht `flask --app wsgi:app datlaeuft-run-safety-inspections` ohne zusätzliche Optionen. Der Zeitplan des Cronjobs bleibt unverändert.

Der Lauf markiert abgelaufene Aufträge, erstellt fällige Prüfaufträge für alle aktiven Prüfgruppen einschließlich der Spielplätze und gleicht Zuordnungen und Mängel ab. Anschließend verarbeitet er bei aktivierter Archivierung bis zu 50 ausstehende Originalfotos.

Die Übersicht zeigt danach das Ergebnis mit Uhrzeit und den Zahlen für jeden Schritt. Bricht die Archivierung ab, bleiben die zuvor gespeicherten Aufträge, Zuordnungen und Mängel erhalten. Das Aktualisieren der Seite zeigt das eigene Ergebnis erneut. Es startet keinen weiteren Lauf.

## Meldungen prüfen und zur Kenntnis nehmen

Unter **Verkehrssicherung → Nicht vorhanden** stehen Meldungen aus laufenden und abgeschlossenen Prüfungen. Die Liste enthält nur Prüfpunkte, die ein Prüfer selbst als „Nicht vorhanden“ bewertet hat. Gemeinsame Prüfbausteine und automatisch ausgenommene Punkte bleiben ausgeblendet.

- **Offen** zeigt beim Aufruf nur Meldungen, die noch niemand bestätigt hat.
- **Zur Kenntnis genommen** zeigt bereits bestätigte Meldungen. In der Spalte **Kenntnisnahme** stehen der Name und der Zeitpunkt in Berliner Ortszeit. Die neuesten Bestätigungen stehen zuerst.
- **Alle** zeigt offene und bestätigte Meldungen gemeinsam. Die Spalte **Kenntnisnahme** lässt sich nach dem Zeitpunkt sortieren und nach Name, Datum oder Uhrzeit filtern.

Wenn bei einer Spielplatzprüfung alle eigenen Prüfpunkte eines Geräts als „Nicht vorhanden“ bewertet wurden, fasst die Liste sie je Prüfauftrag zusammen. So erscheint eine Wippe mit 30 fehlenden Prüfpunkten einmal als **Gesamtes Gerät (30/30)**. Gemeinsame Prüfbausteine und automatisch ausgenommene Punkte zählen dabei nicht mit. Ist ein Punkt noch ungeprüft oder anders bewertet, bleiben die Meldungen einzeln sichtbar. Geräte mit nur einem eigenen Prüfpunkt behalten die Einzelanzeige.

Ein Klick auf **Gesamtes Gerät** zeigt die Prüfpunkte der gewählten Ansicht mit Begründung, Prüfer und Prüfzeit. Bei bestätigten Punkten ist einzeln ersichtlich, wer sie wann zur Kenntnis genommen hat. Die Sortierung der Sammelzeile richtet sich in der Spalte **Kenntnisnahme** nach der letzten Bestätigung. Suche und Spaltenfilter finden die Angaben auch in zugeklappten Zeilen. **Prüfauftrag öffnen** zeigt die gesamte Prüfung. Wer Spielplätze verwaltet, gelangt über **Gerät bearbeiten** direkt zum Gerät.

**Zur Kenntnis nehmen** entfernt die Meldung für alle aus der Ansicht **Offen**. Bei einer Sammelzeile gilt die Bestätigung für alle darin offenen Punkte, auch wenn ein Filter nur zu einem davon passt. Frühere Bestätigungen der anderen Punkte bleiben erhalten. Hat sich die Auswahl inzwischen geändert, wird die Liste neu geladen und kein Punkt bestätigt. Die Bestätigung wird je Prüfpunkt protokolliert. Prüfergebnisse und Gerätebestand bleiben unverändert. Eine neue Bewertung als „Nicht vorhanden“ erscheint wieder unter **Offen**. Die Liste zeigt nur die aktuelle Bewertung je Prüfpunkt.

Die bisherige Verkehrssicherungsauswertung mit Excel-Export befindet sich unter **Verkehrssicherung → Auswertung**. Gespeicherte Links bleiben gültig.

## „Nicht vorhanden“ mit oder ohne Begründung

Unter **Verkehrssicherung → Prüfdetailpläne** den Detailplan oder Prüfbaustein öffnen. Unter **Planvorgabe für „Nicht vorhanden“** stehen **Zulassen mit Begründung**, **Zulassen ohne Begründung** und **Sperren** zur Auswahl. Die erste Option ist bei neuen Plänen voreingestellt. Bei einer veröffentlichten Version genügt **Vorgabe speichern**. Beim Bearbeiten eines Entwurfs wird die Planvorgabe bereits mit **Entwurf speichern** für alle Versionen wirksam. Die Massenänderung setzt dieselbe Vorgabe für alle ausgewählten Pläne.

Für eine Ausnahme im Entwurf beim Prüfpunkt unter **Vorgaben** die gewünschte Regel wählen und die Version veröffentlichen.

| Auswahl am Prüfpunkt | Wirkung |
| --- | --- |
| Planvorgabe | Der Punkt folgt auch späteren Änderungen der Planvorgabe. |
| Zulassen mit Begründung | Der Prüfer muss eine Begründung angeben. |
| Zulassen ohne Begründung | Der Prüfer kann die Bewertung ohne Text abgeben. |
| Sperren | Die Bewertung steht für diesen Punkt nicht zur Auswahl. |

Beim Erstellen eines Prüfauftrags wird die gültige Regel je Prüfpunkt übernommen. Für Spielplätze gilt die Vorgabe des jeweiligen Prüfbausteins. [Änderungen an Spielplatzprüfungen](spielplatzverwaltung.md#geänderte-prüfvorgaben) erreichen auch offene Aufträge. Wenn für eine gemeinsame Vorlage die Begründung entfällt, übernehmen bereits mobil vorbereitete Prüfungen diese Erleichterung für Punkte mit Planvorgabe. Abweichende Einzelregeln, Sperren und Fotopflichten bleiben erhalten. Bei Mängeln ist weiterhin eine Beschreibung erforderlich.

Die API liefert je Ergebnis `allow_not_present` und `require_not_present_note`. Fehlt das zweite Feld, verlangt WattNu weiterhin eine Begründung. Ältere App-Versionen fragen auch bei optionaler Begründung nach einem Text.

In CSV- und XLSX-Dateien bedeutet „Ja“ in der Spalte „Nicht vorhanden zulassen“ weiterhin „Zulassen mit Begründung“. „Ohne Begründung“ erlaubt die Bewertung ohne Text. „Nein“ sperrt sie. Bei Prüfpunkten übernimmt „Planvorgabe“ oder eine leere Zelle die Regel des Plans. Beim Import wird die Planzeile nur mit „Planangaben aus der Datei übernehmen“ übernommen. Fehlt die Vorgabe in der Planzeile, bleibt die bestehende Auswahl erhalten.

## Zeitpauschalen ändern

1. Die gewünschten Zeilen auswählen. Die Spalte „Zeitpauschale“ zeigt die bisher gespeicherten Minuten.
2. Unter „Zeitpauschale (Minuten)“ einen gemeinsamen Wert eingeben. Das Feld kann leer bleiben, wenn nur einzelne Zeilen geändert werden sollen.
3. Bei Bedarf unter „Neu (Min.)“ einen eigenen Wert eintragen. Dieser hat für die jeweilige Zeile Vorrang. Mit `0` lässt sich die Pauschale entfernen. Sind beide Felder leer, bleibt die bisherige Pauschale erhalten.
4. Die Anzahl der ausgewählten Zeilen prüfen und die Änderungen übernehmen.

Die Einstellungen gelten für alle Versionen eines Detailplans und auch für offene Prüfaufträge. Veröffentlichte Prüfinhalte und bereits gebuchte Zeiten bleiben erhalten.

## Prüfzeit in WattNu bestätigen

WattNu fragt bei jedem Abschluss die gesamte Prüfzeit ab. Der Prüfer kann die vorgeschlagene Zeit bestätigen oder ändern. Ohne Pauschale bleibt das Feld leer und der Prüfer muss 1 bis 1440 ganze Minuten eingeben. Auch eine Ergänzungsprüfung am Spielplatz benötigt eine eigene Zeitangabe. Die Pauschale der Hauptprüfung wird dafür kein zweites Mal vorgeschlagen.

Das Backend zuerst aktualisieren. Es liefert die Vorgabe pro Auftrag als `suggested_duration_minutes`. WattNu übermittelt die bestätigte Gesamtzeit als `duration_minutes`. Diese Zeit wird auch dann gebucht, wenn sich der Plan vor der Synchronisierung eines Offline-Abschlusses ändert.

Die Option „Prüfzeit auch in älteren App-Versionen abfragen“ betrifft die bisherige Zeitabfrage. Ist sie aktiv, verlangt das Backend auch dort eine Zeitangabe. Sonst gilt für ältere Abschlüsse ohne übermittelte Minuten die beim Eingang gültige Pauschale einschließlich Zuschlag. Fehlt die Pauschale, entsteht in diesem Fall nur das Protokoll.

Der Server prüft die vollständige Auswahl und alle Änderungswerte vor dem Speichern. Änderungen und Audit-Einträge werden gemeinsam in einer Transaktion gespeichert. Pro geändertem Detailplan werden Benutzer, vorherige und neue Werte protokolliert. Die Berechtigung entspricht der Einzelbearbeitung.

## Objektbezogene Zeitzuschläge

Unter **Verkehrssicherung → Prüfdetailpläne → Zeitzuschläge** lässt sich eine höhere Pauschale für einzelne Objekte einrichten. Die gleiche Verwaltung ist in der Einzelbearbeitung neben „Zeiterfassung speichern“ erreichbar. Die Zahl in Klammern gibt an, wie viele Regeln für den Plan gespeichert sind.

Ein Objekt über IdNum, Name oder Adresse suchen, den Treffer auswählen und die zusätzlichen Minuten speichern. Ein neuer Wert für dasselbe Objekt ersetzt den vorherigen Zuschlag. Über „Entfernen“ gilt wieder die Grundpauschale.

Für mehrere Objekte eine CSV-, XLSX- oder XLS-Datei mit den folgenden Spalten in dieser Reihenfolge verwenden. Bei Excel die IdNum als Text formatieren, damit führende Nullen erhalten bleiben.

| Objekttyp | IdNum | Zuschlag |
| --- | --- | --- |
| Wirtschaftseinheit | 0012 | 10 |
| Gebäude | 0012.03 | 15 |
| Nutzungseinheit | 0012.03.01 | 5 |

Die Spalte „Zuschlag“ ist optional. Der gemeinsame Wert im Formular gilt für alle Zeilen ohne eigenen Zuschlag. Es sind nur positive ganze Minuten zulässig. „Import prüfen“ zeigt die gefundenen Objekte, den bisherigen Zuschlag und die neue Gesamtzeit. Erst „Zuschläge übernehmen“ speichert die Änderungen. Andere Objekte bleiben unverändert. Identische Zeilen zählen einmal. Bei widersprüchlichen Zuschlägen, unbekannten, inaktiven oder mehrdeutigen Objekten muss die Datei korrigiert werden.

Der Zuschlag gilt für alle Versionen des Detailplans und genau das geprüfte Objekt, bestimmt durch Prüfebene und ERP-ID. Ein Gebäudezuschlag gilt damit nur für Prüfungen am Gebäude. Prüfungen einzelner Nutzungseinheiten benötigen eigene Regeln. Spielplatzprüfungen und Prüfbausteine erhalten keine eigenen Objektzuschläge.

Bei 20 Minuten Grundpauschale und 10 Minuten Zuschlag schlägt WattNu 30 Minuten vor. Ändert der Prüfer den Wert auf 25 Minuten, bucht das Backend genau 25 Minuten. Der Zuschlag ist im Vorschlag bereits enthalten. Ohne Grundpauschale bleiben die Zuschläge gespeichert und ruhen.
