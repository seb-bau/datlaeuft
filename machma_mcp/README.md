# Verkehrssicherung über MachMa!

Die Erweiterung ist ab Werk aus. Die [bestehenden Lesewerkzeuge](../reporting_mcp/DETAILS.md) laufen weiter. Für die Aktivierung werden ein zusätzlicher delegierter Bereich, ein lokaler Anwendungsprozess und eine Aktualisierung der Werkzeuge benötigt. Ein Git-Update allein aktiviert keine Schreibrechte.

## Welche Aktionen verfügbar sind

| Bereich | Funktionen |
| --- | --- |
| Prüfdetailpläne | Kategorien mit Symbol, Pläne und Bausteine, Prüfpunkte, Revisionen, Veröffentlichung, Löschen, Massenänderungen, Zeiterfassung, Zuschläge, Import und Export |
| Zeitpläne und Prüfgruppen | Anlage und Änderung, Objektsuche und Import, feste Zuordnungen, fällige Prüfungen erzeugen, unbearbeitete Aufträge zurücksetzen und Gruppen löschen |
| Prüfaufträge und Mängel | Zuweisen, abbrechen, Mangel verwerfen, wieder öffnen, Instandhaltungsauftrag mit Übergabe an Wowiport vormerken |
| Prüfprotokolle | Versionen erzeugen, korrigieren, PDF abrufen und die DMS-Archivierung erneut anstoßen |
| Spielplätze | Standort und Koordinaten, Geräte, Gerätetypen, Bezeichnungen und Bausteine, Pläne, Prüferzuweisung, Erzeugung und Neuerstellung offener Prüfungen |
| Auswertung | Prüfgruppenbericht als Excel |

Der Katalog enthält die Schreibaktionen der vier Webbereiche `safety_inspection_admin`, `safety_inspection_jobs_admin`, `safety_inspection_protocol_admin` und `playgrounds`. Der Test vergleicht die registrierten POST-Endpunkte einschließlich der Varianten mit unterschiedlichen IDs. Aktionen der mobilen Offline-API, allgemeine Stammdatenverwaltung und freie SQL-Befehle liegen außerhalb dieser Schnittstelle.

## Ablauf im Chat

1. `inspection_actions` zeigt die verfügbaren Aktionen und Eingabefelder des angemeldeten Kontos. `inspection_view` mit der Aktion `choices` liefert Auswahllisten für die Prüfverwaltung. Die bisherigen Leseabfragen bleiben für die Objektsuche verfügbar.
2. Mit `inspection_view` für die konkrete Aktion die Ziel-IDs und den Stand prüfen. Eingaben bestehen aus `action`, `ids` und `fields`. Bei einer vorhandenen Prüfgruppe lassen sich einzelne ERP-IDs in `add_targets` oder `remove_targets` übergeben. `target_ids` ersetzt die gesamte Liste. Für einen Planentwurf ersetzt `items` alle Zeilen. Beim Bearbeiten vorhandener Zeilen die stabilen Schlüssel übernehmen.
3. `inspection_preview` liefert den Entwurf, die Zielobjekte, geänderte Felder und die Bestätigungsdaten. Die vollständige Vorschau prüfen. Die fachliche Validierung der Webfunktion erfolgt beim Speichern. Der Entwurf reserviert keine Datensätze.
4. Erst nach Freigabe `inspection_apply` mit dem unveränderten Wert von `confirmation` und der `preview_id` aufrufen. Der Schreibdienst prüft die Berechtigungen und den vorgemerkten Stand erneut. Er verbraucht die Vorschau vor der Ausführung. Bei einer Abweichung den aktuellen Stand laden und eine neue Vorschau erstellen.
5. Status und betroffene Datensätze nachprüfen. Bei Zeitüberschreitung oder unklarem Ausgang keine automatische Wiederholung vornehmen. Der ausgeführte Vorgang erhält beim Commit zusätzlich zum Webprotokoll den Audit-Eintrag `machma_mcp.inspection` mit Konto, Aktion, Ziel-IDs und Vorgangskennung.

**Freigabe im Client**  
Für `inspection_apply` die Bestätigung bei jedem Aufruf verlangen und die Ausführung ohne Nachfrage deaktivieren. Die Bestätigungsdaten binden die Ausführung an die Vorschau. Ein Client mit gültiger Berechtigung erhält beide Werte und kann sie selbst zurücksenden. Der Server kann daraus keinen menschlichen Klick ableiten. Vor einer produktiven Nutzung besonders die Freigabe für Löschungen, Serienänderungen, Aufträge, Archivierung und Geokodierung prüfen.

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

Den Socket vor dem Schreibdienst bereitstellen. Nach dem Aktualisieren der Werkzeuge zuerst den Aktionskatalog und eine Vorschau ohne Ausführung prüfen. Zum Abschalten die Erweiterung im Lesedienst deaktivieren, den Prozess neu starten und Socket sowie Schreibdienst stoppen. Bereits ausgeführte Vorgänge bleiben erhalten.

Die Tests benötigen die Abhängigkeiten der Anwendung und des MCP-Servers. Sie nutzen temporäre SQLite-Datenbanken, einen lokalen Socket-Test und synthetische Identitäten. Vor der Inbetriebnahme die Dienstvorlagen, den Zugriff auf Medien und die Freigabe der Ausführungsaktion vor Ort prüfen.

```bash
PYTHONPATH="$PWD/tests:$PWD" python -B -m unittest test_machma_inspections test_machma_transport reporting_mcp.test_server reporting_mcp.test_details
```
