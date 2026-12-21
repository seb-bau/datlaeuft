# Verkehrssicherung über MachMa!

Die Erweiterung ist ab Werk aus. Die [bestehenden Lesewerkzeuge](../reporting_mcp/DETAILS.md) laufen weiter. Für die Aktivierung werden ein zusätzlicher delegierter Bereich, ein lokaler Anwendungsprozess und eine Aktualisierung der Werkzeuge benötigt. Ein Git-Update allein aktiviert keine Schreibrechte.

Für eine vorhandene Installation siehe [Dienste aktualisieren, Tunnel beim Systemstart aktivieren und ChatGPT-Verbindung erneuern](BETRIEB.md).

## Welche Aktionen verfügbar sind

| Bereich | Funktionen |
| --- | --- |
| Prüfdetailpläne | Kategorien mit Symbol, Pläne und Bausteine, Prüfpunkte, Revisionen, Veröffentlichung, Löschen, Massenänderungen, Zeiterfassung, Zuschläge, Import und Export |
| Zeitpläne und Prüfgruppen | Anlage und Änderung, Objektsuche und Import, feste Zuordnungen, fällige Prüfungen erzeugen, unbearbeitete Aufträge zurücksetzen und Gruppen löschen |
| Prüfaufträge und Mängel | Zuweisen, abbrechen, Mangel verwerfen, wieder öffnen, Instandhaltungsauftrag mit Übergabe an Wowiport vormerken |
| Prüfprotokolle | Versionen erzeugen, korrigieren, PDF abrufen und die DMS-Archivierung erneut anstoßen |
| Spielplätze | Standort und Koordinaten, Geräte, Gerätetypen, Bezeichnungen und Bausteine, Einzel- und Sammelanlage von Prüfplänen, Prüferzuweisung, Erzeugung und Neuerstellung offener Prüfungen |
| Auswertung | Prüfgruppenbericht als Excel |

Der Katalog enthält die Schreibaktionen der vier Webbereiche `safety_inspection_admin`, `safety_inspection_jobs_admin`, `safety_inspection_protocol_admin` und `playgrounds`. Der Test vergleicht die registrierten POST-Endpunkte einschließlich der Varianten mit unterschiedlichen IDs. Aktionen der mobilen Offline-API, allgemeine Stammdatenverwaltung und freie SQL-Befehle liegen außerhalb dieser Schnittstelle.

## Spielplatzpläne gesammelt anlegen

Die Aktion `play_plan_bulk` benötigt Verwaltungsrechte. Zuerst mit `inspection_view` und allen geplanten Eingaben die Auswirkungen prüfen. Die Vorschau zählt neue, vorhandene und blockierte Pläne sowie sofort entstehende Aufträge. Sie enthält die Gründe je Spielplatz und Prüfart. Wenn kein Plan angelegt werden kann, steht nur die Lesevorschau zur Verfügung.

| Feld in `fields` | Bedeutung |
| --- | --- |
| `scope` | `all` für alle aktiven Plätze oder `selected` für eine Auswahl |
| `playground_ids` | Nur bei `selected` eine nicht leere Liste eindeutiger lokaler Spielplatz-IDs |
| `plans` | Objekt mit mindestens einem der Schlüssel `visual`, `operational`, `annual`. Jeder Schlüssel enthält die Vorgaben für eine Prüfart. |

Je Prüfart sind `template_id` für den veröffentlichten Platzbaustein, `schedule_id` und `first_period_start` im Format JJJJ-MM-TT erforderlich. Für die Zuständigkeit entweder `fallback_user_id` als festen Prüfer oder `department_id` mit optionaler `fallback_user_id` wählen. `automatic_archive` ist standardmäßig aktiv, `due_at_period_start` inaktiv. Optional alle drei Felder `corrective_commission_type_erp_id`, `corrective_craft_activity_id` und `corrective_task_template_id` angeben.

Mit denselben Eingaben über `inspection_preview` eine einzige Karte für alle anlegbaren Pläne öffnen. Erst die Freigabe in der Karte löst bei aktiviertem Schreibbetrieb die [Sammelanlage im Web](../docs/spielplatzverwaltung.md#prüfpläne-gesammelt-anlegen) aus. Vorhandene und deaktivierte Pläne sowie blockierte Kombinationen bleiben unverändert. Bei einem geänderten Stand die Auswahl erneut prüfen.

## Mehrere Änderungen in einer Karte

Für einen Auftrag mit mehreren Änderungen die jeweiligen Stände mit `inspection_view` prüfen. Anschließend genau einmal `inspection_preview` mit der Liste `commands` aufrufen. Bei einer Einzeländerung bleibt `command` gültig. Pro Aufruf nur eine der beiden Varianten verwenden.

Für acht Kategorien enthält die Liste acht Einträge. Die Karte zeigt alle acht Namen und einmal **Alle 8 ausführen** und **Abbrechen**.

```json
{
  "commands": [
    {"action": "category_create", "fields": {"name": "Dächer"}},
    {"action": "category_create", "fields": {"name": "Fassaden"}},
    {"action": "category_create", "fields": {"name": "Treppen"}},
    {"action": "category_create", "fields": {"name": "Fenster"}},
    {"action": "category_create", "fields": {"name": "Türen"}},
    {"action": "category_create", "fields": {"name": "Wege"}},
    {"action": "category_create", "fields": {"name": "Beleuchtung"}},
    {"action": "category_create", "fields": {"name": "Grünflächen"}}
  ]
}
```

Auch unterschiedliche Schreibaktionen mit bereits bekannten IDs und einzelnen Uploads sind möglich. Eine Liste umfasst 1 bis 100 Einträge innerhalb des Anfragelimits von 128 KiB. Große Felder vorab hochladen. Bei Überschreitungen die Auswahl prüfen und nie eigenständig auf mehrere Karten verteilen. Getrennte Aufrufe lassen sich nachträglich nicht zu einer Karte verbinden.

Die gesamte Liste erhält eine kontogebundene, einmal verwendbare Freigabe für fünf Minuten. Alle Einträge werden vor der ersten Änderung und unmittelbar vor ihrer Ausführung geprüft. Widersprechen sich die Änderungen, hat sich der Stand geändert oder lehnt ein Formular die Eingaben ab, wird die gemeinsame Datenbanktransaktion verworfen. Ausgeführte externe Abfragen wie die Koordinatensuche lassen sich nicht zurücknehmen. Bei unklarer Rückmeldung den Stand in MachMa! nachsehen. Die Audit-Einträge teilen sich die Vorgangskennung.

## Ablauf im Chat

1. `inspection_actions` zeigt die verfügbaren Aktionen und Eingabefelder des angemeldeten Kontos. `inspection_view` mit der Aktion `choices` liefert Auswahllisten für die Prüfverwaltung. Die bisherigen Leseabfragen bleiben für die Objektsuche verfügbar.
2. Mit `inspection_view` für die konkrete Aktion die Ziel-IDs und den Stand prüfen. Jeder Eintrag besteht aus `action`, `ids` und `fields`. Bei einer vorhandenen Prüfgruppe lassen sich einzelne ERP-IDs in `add_targets` oder `remove_targets` übergeben. `target_ids` ersetzt die gesamte Liste. Für einen Planentwurf ersetzt `items` alle Zeilen. Beim Bearbeiten vorhandener Zeilen die stabilen Schlüssel übernehmen.
3. `inspection_preview` öffnet die MachMa!-Karte in ChatGPT. Die vollständige Vorschau mit Ziel, Eingaben, bisherigen Werten und Folgen prüfen. Die fachliche Validierung der Webfunktion erfolgt beim Speichern. Der Entwurf reserviert keine Datensätze.
4. In der Karte **Änderung ausführen**, bei mehreren Änderungen **Alle … ausführen** oder **Abbrechen** wählen. Eine Textantwort kann keine Freigabe ersetzen. Der Schreibdienst verbraucht den Vorgang einmalig und prüft vor der Ausführung das Konto, die Fachrechte und den vorgemerkten Stand erneut. Bei einer Abweichung den aktuellen Stand laden und eine neue Vorschau erstellen.
5. Status und betroffene Datensätze nachprüfen. Bei Zeitüberschreitung oder unklarem Ausgang keine automatische Wiederholung vornehmen. Der ausgeführte Vorgang erhält beim Commit zusätzlich zum Webprotokoll den Audit-Eintrag `machma_mcp.inspection` mit Konto, Aktion, Ziel-IDs und Vorgangskennung.

**Freigabe im Client**

Das frühere Werkzeug `inspection_apply` entfällt. Nur die Kartenoberfläche soll `inspection_decide` sehen. Die Freigabedaten stehen ausschließlich in den Metadaten des Werkzeugergebnisses. Die sichtbaren Inhalte und die über `inspection_page` abrufbaren Abschnitte enthalten keine Freigabedaten. Die Karte lädt fehlende Abschnitte vor der Freigabe und sendet eine Entscheidung nur nach einer direkten Bedienung. Bei einem Fehler keine automatische Wiederholung vornehmen.

Die Trennung zwischen Modell und Oberfläche setzt einen vertrauenswürdigen Client voraus, der die [Sichtbarkeit der Werkzeuge und der Ergebnisdaten](https://developers.openai.com/plugins/reference) beachtet. Ein eigenständiger Client mit gültigem Token kann die vollständige MCP-Antwort lesen. Der Server kann den menschlichen Klick nicht unabhängig vom Client belegen. Bei fehlender Karte, sichtbaren Freigabedaten im Chat oder einem für das Modell verfügbaren Entscheidungswerkzeug den Testbetrieb beibehalten.

**Dateien und lange Antworten**  
`inspection_upload` nimmt Base64-Teile bis 96.000 Zeichen mit Dateinamen und Byte-Offset entgegen. Die Rückgabe enthält die Kennung und den nächsten Offset. Die Obergrenze beträgt 5 MiB, bei Kategoriesymbolen zusätzlich 1 MiB im Webformular. `file_upload` verweist auf die Datei, `fields_upload` auf große JSON-Eingaben. Ein Import zeigt zunächst die gelesenen Daten. Große Ergebnisse und Downloads bis 32 MiB mit `inspection_page` bis zum leeren Folge-Offset abrufen. JSON-Teile aneinanderhängen, Dateiteile Base64-dekodieren. Zwischendaten sind kontogebunden und werden höchstens fünf Minuten lang für den Abruf vorgehalten. Ein Neustart verwirft alle offenen Vorgänge.

## Architektur

Der bisherige MCP-Einstiegspunkt und die Lesewerkzeuge bleiben verfügbar. Der optionale Schreibdienst läuft als eigener Prozess mit der Konfiguration und den Berechtigungen der Webanwendung. Der Lesedienst erhält keine zusätzlichen Datenbankrechte. Die Kommunikation zwischen beiden Prozessen erfolgt über einen lokalen Unix-Socket. Es ist kein zusätzlicher HTTP-Endpunkt erforderlich.

Der Schreibdienst kontrolliert die lokale Prozessidentität und prüft das delegierte Token erneut. Die Freigabe erfordert einen übereinstimmenden Mandanten, eine konkrete Gruppe und ein aktives Anwendungskonto. Die Webfunktionen prüfen die jeweiligen Fachrollen und Formulare. Es gibt keine freie Auswahl von URL, Benutzerkonto oder Datenbank.

## Betrieb und Tests

Die Erweiterung benötigt den Detailmodus und die explizite Aktivierung über `MCP_ENABLE_INSPECTIONS`. Der zusätzliche delegierte Bereich `Inspections.Write` gilt für alle sechs neuen Werkzeuge. Wer ausschließlich die bisherigen Lesewerkzeuge nutzt, benötigt diesen Bereich nicht. Die Anwendung muss unverändert mit ihrer lokalen Produktivkonfiguration laufen. Für Testsysteme ist keine Anbindung vorgesehen.

Die systemd-Vorlagen mit der Endung `.in` müssen vor der Installation lokal angepasst werden. Die Platzhalter stehen für ein eigenes Anwendungskonto, die Gruppe des Lesedienstes, das Anwendungsverzeichnis, den Python-Interpreter des Schreibdienstes, die geschützte Umgebung und die Verzeichnisse für Protokolle und Fotos. Beide Dienste benötigen denselben Stand der gemeinsamen Module.

Die Dienstvorlage blendet die bisherigen Inhalte des Instanzverzeichnisses und der Fotoablage aus. Sie bindet die Konfigurationsdatei, die vorhandenen Prüfprotokolle und den Unterordner `safety_inspections` der Fotoablage zum Lesen ein. Für Schreibzugriffe vor dem Start drei Unterordner anlegen.

| Basis | Unterordner | Zweck |
| --- | --- | --- |
| Protokollablage | `machma` | Neue Versionen von Prüfprotokollen |
| Fotoablage | `safety_commissions` | Kopien der Prüffotos für neue Mängelaufträge |
| Instanzverzeichnis | `dms_documents/safety_protocols` | DMS-Kopien der Protokolle, auch bei deaktivierter Archivierung |

Die Webanwendung und die Archivierung müssen die neu angelegten Dateien lesen können. Der bisherige Ablageort von Protokollen und Fotos aus der Webanwendung bleibt erhalten. Der Dienst benötigt keinen Zugriff auf die übrige DMS-Ablage, fremde Auftragsfotos oder Rechnungsanhänge.

Vor der Freigabe mit einem kurzlebigen Dienst und denselben systemd-Pfadregeln prüfen, dass die Konfiguration lesbar und die drei Unterordner beschreibbar sind. Bestehende Originale müssen schreibgeschützt sein. Die übrigen Instanzdaten müssen ausgeblendet bleiben. Nach dem Austausch einer eingebundenen Konfigurationsdatei den Schreibdienst neu starten.

**Inbetriebnahme der Karte**

1. Schreibdienst und Socket stoppen. Beide Prozesse auf denselben Git-Stand bringen. Beim separaten Installieren des Lesedienstes auch `machma_mcp/core/approval.html` neben `gateway.py` kopieren. Der Lesedienst liest diese Datei beim Start. Es sind keine zusätzlichen Browserpakete auf dem Server erforderlich.
2. Beide Dienste mit `MCP_ENABLE_INSPECTIONS=1` konfigurieren. Im Schreibdienst `MCP_ENABLE_INSPECTION_APPLY` zunächst weglassen oder auf `0` setzen. Im Testbetrieb sind auch nach einem bestätigten Klick keine fachlichen Schreibaktionen möglich. Normale Abfragen lesen weiterhin echte Daten.
3. Lesedienst neu starten und die Werkzeuge in ChatGPT aktualisieren. Der Server meldet zwölf Werkzeuge, davon elf für das Modell und eines nur für die Oberfläche. Den Socket vor dem Schreibdienst bereitstellen. Mit `inspection_actions` den Zugriff prüfen.
4. Eine Vorschau für eine neue Kategorie mit einem erfundenen Namen anfordern. **Freigabe testen** muss ausdrücklich bestätigen, dass nichts gespeichert wurde. Mit jeweils einer neuen Vorschau auch **Abbrechen** und den Ablauf nach fünf Minuten prüfen. Bei fehlender Karte oder unklarem Ergebnis keine Ausführung freischalten.
5. Erst nach erfolgreichem Test ausschließlich im Schreibdienst `MCP_ENABLE_INSPECTION_APPLY=1` setzen und diesen neu starten. Alte Vorschauen verlieren ihre Gültigkeit. Die Karte zeigt jetzt **Änderung ausführen**. Zum Wechsel zurück in den Testbetrieb den Schalter auf `0` setzen und den Schreibdienst neu starten.
6. Zum vollständigen Abschalten die Erweiterung im Lesedienst deaktivieren, den Prozess neu starten und Socket sowie Schreibdienst stoppen. Bereits ausgeführte Vorgänge bleiben erhalten.

Die Tests benötigen die Abhängigkeiten der Anwendung und des MCP-Servers. Sie nutzen temporäre SQLite-Datenbanken, einen lokalen Socket-Test und synthetische Identitäten. Bei installiertem Google Chrome und passendem ChromeDriver prüft der optionale Kartentest die Bedienung in einem eingebetteten Fenster mit simulierter ChatGPT-Verbindung.

```bash
PYTHONPATH="$PWD/tests:$PWD" python -B -m unittest test_machma_inspections test_machma_transport test_machma_card reporting_mcp.test_server reporting_mcp.test_details
```
