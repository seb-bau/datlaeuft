# Fachliche Leseabfragen für MachMa!

Der optionale Modus ergänzt die drei Summenberichte um Listen, Auswertungen und den Abgleich von Gebäuden mit einem Prüfdetailplan. Der Katalog hat 47 Bereiche. Die Auswahl ist auf die lokale Datenbank `wattnu` und ein festes Entra-Konto beschränkt. Ein Update des Repositorys allein ändert den laufenden Dienst und die Datenbankrechte nicht.

## Was der Chat sehen kann

* `data_catalog` liefert die Bereiche des Kontos. Mit einem Bereichsnamen liefert es die freigegebenen Felder, Datentypen, Verknüpfungen und Filterhinweise.
* `query_records` liefert einzelne Datensätze, gefilterte Listen, Anzahlen, Summen, Mittelwerte, Minima und Maxima. Bis zu drei Gruppierungsfelder und eine Verknüpfung mit oder ohne passende Gegenstücke sind möglich. Ein Auftrag mit zwei verknüpften Rechnungen zählt bei einer Existenzprüfung einmal.
* `building_coverage` gleicht alle aktiven Gebäude mit genau einer Prüfdetailplan-ID ab. Die Summen gelten für den gesamten Bestand. Die Listen der Lücken, Mehrfachzuordnungen, ausgeschlossenen oder abgedeckten Gebäude sind seitenweise abrufbar.

Die Ansichten bilden ausgewählte Felder und Rechte der Webanwendung ab. Änderungen an den Rollen, Sperrregeln und Filtern der Webanwendung müssen auch in diesem Katalog überprüft werden. Persönliche Filtereinstellungen der Oberfläche werden nicht übernommen. Die Anbindung startet keine Synchronisation und ruft keine Webrouten auf. Sie liest den gespeicherten Stand, der von aktuellen Daten in Wowiport oder berechneten Anzeigen in der Oberfläche abweichen kann.

| Berechtigung in MachMa! | Beispiele für Bereiche |
| --- | --- |
| Administration oder Vorarbeiter | Aufträge, Positionen, Termine, Tickets, Lager, Leistungen, aktive Vertragsdaten und Leerstände |
| Administration, Vorarbeiter oder Prüfverwaltung | Wirtschaftseinheiten, Gebäude und Nutzungseinheiten |
| Berechtigung zur Arbeitsprüfung | Auftrags- und Prüfzeiten, Materialbuchungen |
| Prüfverwaltung oder Administration | Prüfdetailpläne, Versionen, Prüfzeitpläne, Gruppen, Prüfobjekte und Gebäudeabdeckung |
| Prüfkontrolle, Prüfverwaltung oder Administration | Prüfaufträge, Ergebnisse, Mängel, Protokollstatus, Spielplätze und Geräte |
| Rechnungsrecht oder Administration | Rechnungen, Positionen und Auftragszuordnung |
| Angebotsrecht oder Administration | Angebote und Positionen |
| Administration | Benutzer, externe Handwerker, Gewerke, Abteilungen, Buchungskreise, freie Zeiten, ERP-Übertragungen |

Im erweiterten Betrieb erfordert der bisherige Bericht zum Auftragsbestand die Rechte der Auftragsliste. Die beiden technischen Berichte erfordern Administration. Alle drei liefern weiterhin unternehmensweite Summen. Die persönliche Sicht auf mobile Aufträge wird nicht über diese Berichte abgebildet.

**Datenfreigabe vorab prüfen.** Namen, Adressen, Leistungsdaten, Beträge sowie Freitexte aus Aufträgen, Tickets und Prüfungen können an ChatGPT übermittelt werden. Auch Freitexte können Kontaktdaten oder vertrauliche Angaben enthalten. Der Katalog enthält keine separaten Mieterkontaktfelder, Bankverbindungen, Passwörter, technischen Rohdaten, Dateiinhalte, Bilder oder Nachrichtenverläufe. Den Katalog in `catalog.py` vor der Aktivierung mit den für dieses Konto vorgesehenen Datenbereichen abgleichen. Nur benötigte Felder abrufen.

## Beispiele für den Chat

* „Zeige die aktiven Aufträge, die Max Mustermann als Handwerker zugewiesen sind. Unterscheide gleichnamige Personen. Zeige Nummer, Titel und Frist.“ Hierfür in `commissions` zunächst nach `craftsman` und `active=1` filtern und nach `craftsman_key` gruppieren. Für den gewählten Schlüssel die Zeilen abrufen. `official` steht für die Sachbearbeitung und `creator` für die Erstellung.
* „Welche Aufträge von Max Mustermann haben den Status Nicht abgeschlossen?“ In der aktiven Liste zusätzlich `display_status=completion_review` setzen. Die Anzeige trennt abgelehnte Aufträge. Die breitere aktive Liste schließt erledigte, stornierte, gelöschte und zur Prüfung bereits geklärte Aufträge aus.
* „Deckt der Prüfdetailplan Haus alle Gebäude ab? Liste die Lücken nach Adresse auf.“ Die ID in `plans` über Bezeichnung und Verwendung `plan` ermitteln. Bei mehreren Treffern erst klären, welcher gemeint ist. `building_coverage` zählt aktive Gebäude mit aktiver Wirtschaftseinheit und mindestens einer aktiven Nutzungseinheit. Die übrigen aktiven Gebäude separat nennen. Keine positive Aussage bei leerer Grundgesamtheit.
* „Welche offenen Aufträge haben noch keine verknüpfte Rechnung?“ In `commissions` nach `active=1` filtern und mit `related.dataset=invoice_links` und `related.exists=false` abgleichen. Dafür sind beide Rechte erforderlich. Die Verknüpfung berücksichtigt auch Entwürfe und Stornos.
* „Wie viele dringende Mängel je Status gibt es?“ In `defects` nach `severity=defect_urgent` filtern und mit `count` nach `status` gruppieren.
* „Wie viele Minuten je Mitarbeiter wurden im November auf Prüfungen gebucht?“ In `time_entries` nach vorhandenem `safety_inspection_job_id` und `service_date` filtern, `minutes` summieren und nach `employee` gruppieren. Die Gruppierung nach Anzeigenamen kann gleichnamige Mitarbeiter zusammenfassen.

### Bedeutung der Abdeckung

Der Stichtag ist heute in Europe/Berlin. Es zählen direkte, eingeschlossene Gebäudeziele regulärer aktiver Gruppen mit fester, konsistenter Zielmenge, gültigem Beginn und Ende einschließlich des jeweiligen Tages, aktivem Zeitplan und aktivem Detailplan mit veröffentlichter Version. Die Zuordnung erfolgt über die Gebäude-ERP-ID. Ziele auf anderen Ebenen, Spielplatzpläne und historische Prüfaufträge ersetzen keine Gebäudezuordnung.

Die Auswertung prüft die planerische Zuordnung. Sie simuliert weder die vollständige Auftragsgenerierung noch die Verfügbarkeit des Personals. Bei Erzeugungswarnungen die Gruppen prüfen. Für tatsächlich ausgeführte, überfällige oder versäumte Prüfungen zusätzlich `jobs` nach Prüfplan, Status und Zeitraum auswerten.

## Installation für den bestehenden Dienst machma-mcp

1. Die laufende Installation mit den drei Berichten, dem vorhandenen Tunnel und dem separaten Dienstkonto beibehalten. Die folgenden Schritte beziehen sich auf das bestehende Schema `datlaeuft_mcp` mit dem bereits auf zwei Verbindungen und fünf Sekunden je Anweisung begrenzten Konto. `setup.sql` nicht erneut ausführen. Die fachlichen Sichten verwenden ausschließlich die Quelle `wattnu`.
2. Im MachMa!-Benutzerkonto prüfen, ob die Entra-Objekt-ID zu `MCP_USER_ID` gehört. Der Benutzer muss aktiv und ohne direkte oder verknüpfte Sperre sein. Die Mandanten-ID muss mit `entra.tenant_id` übereinstimmen. Eine hinterlegte `entra.allowed_group_id` in den folgenden Schritten übernehmen.
3. In der bisherigen Entra-API zusätzlich `Details.Read` als delegierten Bereich veröffentlichen, dem vorhandenen Client zuweisen und die Zustimmung einholen. Die Zuweisung auf das vorgesehene Konto begrenzen. Falls eine Gruppe konfiguriert ist, [Gruppen-Objekt-IDs im Zugriffstoken](https://learn.microsoft.com/de-de/entra/identity-platform/optional-claims) der API konfigurieren. Der Dienst verlangt die genaue ID in `groups`. Fehlt sie, wird der Zugriff auch bei einer zu großen Gruppenliste abgelehnt. Es gibt keinen Graph-Zugriff über den Dienst.
4. Nach Prüfung des freigegebenen Codes die isolierten Tests mit einem normalen Konto durchführen. Die Datenbanktests starten MariaDB mit einem leeren temporären Verzeichnis und künstlichen Daten ohne Netzwerk. Sie benötigen lokale Serverwerkzeuge. Ohne `MARIADB_BASEDIR` werden sie übersprungen.

```bash
cd /var/projects/wattnu
MARIADB_BASEDIR=/usr /var/projects/machma-mcp/venv/bin/python -B -m unittest -v \
    reporting_mcp.test_server reporting_mcp.test_details \
    reporting_mcp.test_database reporting_mcp.test_detail_database
```

5. Für die Umschaltung den Lesedienst kurz stoppen. Die laufende Webanwendung, uWSGI, HAProxy und den Tunnel unverändert lassen. Die freigegebenen Module in das bestehende, von root verwaltete Verzeichnis installieren.

```bash
cd /var/projects/wattnu
sudo systemctl stop machma-mcp.service
sudo install -o root -g root -m 0644 \
    reporting_mcp/{identity,reports,server,catalog,details,query,provision}.py \
    /var/projects/machma-mcp/reporting_mcp/
sudoedit /etc/machma-mcp.env
```

6. In der weiterhin nur für root lesbaren Konfiguration `MCP_ENABLE_DETAILS=1` und `MCP_ALLOWED_GROUP_ID` ergänzen. Für Letzteres die tatsächliche Gruppen-Objekt-ID eintragen. Nur wenn MachMa! keine Gruppenbeschränkung verwendet, ausdrücklich `MCP_ALLOWED_GROUP_ID=none` setzen. Änderungen an Mandant, Konto oder Gruppenbeschränkung später auch im Lesedienst nachziehen und die Sichten neu einrichten. Die Kontrolle dieser Einstellungen findet beim Einrichten statt. Rollen, Aktivität und Sperren werden bei jeder Abfrage erneut geprüft. Die Gruppenmitgliedschaft bezieht sich auf den Zeitpunkt der Tokenausstellung.
7. SQL mit den geprüften Modulen als administrativer Benutzer erzeugen. Zum Prüfen eine private temporäre Datei verwenden. Sie enthält IDs. Die Datei enthält ausschließlich die Einrichtung des optionalen Modus und ist kein Datenexport.

```bash
(
    set -euo pipefail
    umask 077
    sql_file=$(mktemp)
    trap 'rm -f -- "$sql_file"' EXIT
    sudo systemd-run --quiet --wait --pipe --collect --uid="$(id -un)" \
        --working-directory=/var/projects/machma-mcp \
        --property=EnvironmentFile=/etc/machma-mcp.env \
        /var/projects/machma-mcp/venv/bin/python -B -m reporting_mcp.provision install > "$sql_file"
    test -s "$sql_file"
    less "$sql_file"
    read -r -p "Geprüfte Sichten jetzt einrichten? Zum Fortfahren JA eingeben. " answer
    test "$answer" = JA
    sudo mariadb --protocol=socket < "$sql_file"
)
```

Der erste SQL-Abschnitt vergleicht die Einstellungen mit der Webanwendung über das Administrationskonto. Bei einer Abweichung bricht er vor der ersten Änderung ab. Der Dienst und das neue gesperrte Definer-Konto erhalten keine Rechte auf `app_setting`. Das Definer-Konto erhält die angegebenen Spaltenrechte. Nur die Sichten mit Präfix `web_` werden zusätzlich für das Dienstkonto zum Lesen freigegeben. Einige Sichten können technisch aktualisierbar sein. Der Dienst erhält ausschließlich SELECT und führt die Abfragen in einer schreibgeschützten Transaktion aus. Bei einem Fehler anhalten, da MariaDB DDL einzeln wirksam macht. Keine Fehler mit `--force` überspringen.

8. Das Konto muss genau einmal in `web_access` auftauchen. Die Rollen müssen zum Webkonto passen. Die Grants des Dienstkontos dürfen nur USAGE und SELECT auf die freigegebenen Sichten enthalten. Die letzte Abfrage auf die Quelltabelle muss mit fehlender Berechtigung scheitern.

```bash
sudo -u datlaeuft_mcp mariadb --protocol=socket datlaeuft_mcp \
    -e "SELECT admin, foreman, office, manage, review, invoices, offers FROM web_access"
sudo -u datlaeuft_mcp mariadb --protocol=socket -e "SHOW GRANTS"
sudo -u datlaeuft_mcp mariadb --protocol=socket -e "SELECT id FROM wattnu.commission LIMIT 0"
```

9. Den Dienst starten und die lokale Prüfung wiederholen. Der anonyme Aufruf muss 401 liefern. Im privaten Plugin die Bereiche `<MCP_RESOURCE_URL>/Reports.Read`, `<MCP_RESOURCE_URL>/Details.Read` und [`offline_access` für die Token-Erneuerung](../machma_mcp/BETRIEB.md#3-die-chatgpt-verbindung-einmalig-erneuern) anfordern, die Verbindung neu autorisieren und die Werkzeugliste aktualisieren. Im erweiterten Modus benötigen alle sechs Werkzeuge beide API-Berechtigungen im Zugriffstoken. Als Erstes nur den Katalog abfragen. Anschließend mit identischen Filtern eine Anzahl und einen bekannten Auftrag mit der Weboberfläche abgleichen. Antwortzeiten und Belastung der gemeinsamen MariaDB beobachten.

```bash
sudo systemctl start machma-mcp.service
systemctl is-active machma-mcp.service
curl -sS --noproxy '*' -o /dev/null -w 'HTTP %{http_code}\n' -X POST http://127.0.0.1:8765/mcp
```

Der Dienst führt höchstens eine Auswertung gleichzeitig aus. Eine Auswertung kann mehrere SQL-Anweisungen ausführen. Die Begrenzung auf fünf Sekunden gilt je Anweisung. Die Seiten enthalten höchstens 50 Zeilen, bis zu 15 Felder und rund 20 kB Zeilendaten. Eine Folgeseite beginnt beim zurückgegebenen Offset. Lange Texte lassen sich gezielt mit einer einzelnen ID, `limit=1` und `text_offset` in Schritten zu 1.000 Zeichen weiterlesen. Zwischen Seiten können sich Daten ändern. Summen und Anzahlen direkt über die Datenbank bilden. Der erweiterte Modus speichert keine Ergebnisse zwischen Anfragen.

## Bestehende Gerätesichten aktualisieren

Nach den Migrationen `df7c91e24a63` und `ab41d63e092c` enthält jede Gerätetabelle drei Spalten für Prüfarten. Der Lesedienst erwartet diese Felder auch in `web_equipment` und `web_equipment_types`. Die Katalogübersicht kann einen Bereich bereits anzeigen, während seine Feldabfrage und Verknüpfungen mit ihm noch scheitern.

Bei einer bestehenden Standardinstallation mit älteren Sichten zuerst die [Anwendungsmigrationen](../Readme.md#aktualisierungen-und-datenbankmigrationen) prüfen. Die folgende Aktualisierung einmal vor dem Wechsel auf den neuen Katalog ausführen. Wenn der Katalog bereits läuft, lässt sich die Aktualisierung im Betrieb nachholen. Eine Erstinstallation mit aktuellem `provision install` enthält die neuen Sichten bereits.

Im geprüften Checkout der Webanwendung das SQL mit der Python-Umgebung des Lesedienstes erzeugen und prüfen. Den Pfad zur Umgebung bei Bedarf anpassen.

```bash
cd /var/projects/wattnu
sql=$(/var/projects/machma-mcp/venv/bin/python -B -m reporting_mcp.provision update-equipment)
printf '%s\n' "$sql"
```

Der Befehl erzeugt ausschließlich SQL. Die Prüfung am Anfang des SQL erwartet sechs Quellspalten, die beiden Gerätesichten und `web_access` mit dem ursprünglichen Definer sowie dessen gesperrtes Konto. Das Konto `machma_web_view` erhält SELECT für die jeweils drei Prüfspalten. Die zwei ALTER VIEW übernehmen die Rollenfilter aus dem Katalog. Das Lesekonto `datlaeuft_mcp` behält seine bisherigen Rechte.

Das geprüfte SQL in derselben Shell mit einem MariaDB-Administrationskonto anwenden. MariaDB führt die Änderungen einzeln aus. Bei Fehlern die Ursache beheben und den Block erneut ausführen. Für dieses Update weder `remove` noch `install` aufrufen.

```bash
(
    set -euo pipefail
    test -n "$sql"
    printf '%s\n' "$sql" | sudo mariadb --protocol=socket
    sudo -u datlaeuft_mcp mariadb --protocol=socket datlaeuft_mcp <<'SQL'
SELECT requires_visual_inspection, requires_operational_inspection, requires_annual_inspection
FROM web_equipment_types LIMIT 0;
SELECT requires_visual_inspection, requires_operational_inspection, requires_annual_inspection,
       effective_visual_inspection, effective_operational_inspection, effective_annual_inspection
FROM web_equipment LIMIT 0;
SQL
    echo "Beide Gerätesichten sind lesbar."
)
```

Zum Abschluss `data_catalog` für `equipment` und `equipment_types` sowie eine Zählabfrage für `playgrounds` mit `equipment` als verknüpftem Bereich prüfen.

## Zurück zu den drei Berichten

Den Lesedienst stoppen. Bei vollständig installierter Erweiterung die zusätzlichen Rechte und Sichten mit genau der installierten Version entfernen. Die ursprünglichen drei Sichten und Konten bleiben erhalten.

```bash
sudo systemctl stop machma-mcp.service
cd /var/projects/machma-mcp
set -o pipefail
venv/bin/python -B -m reporting_mcp.provision remove | sudo mariadb --protocol=socket
sudo -u datlaeuft_mcp mariadb --protocol=socket -e "SHOW GRANTS"
sudoedit /etc/machma-mcp.env
```

`MCP_ENABLE_DETAILS=0` setzen, `MCP_ALLOWED_GROUP_ID` entfernen und den Dienst mit `sudo systemctl start machma-mcp.service` starten. Das Plugin auf `Reports.Read` mit `offline_access` zurückstellen, die zusätzliche Entra-Berechtigung entziehen und die Werkzeugliste aktualisieren. Der reine Summenmodus hat wieder die ursprüngliche kontogebundene Freigabe für unternehmensweite Summen. Bereits übermittelte Ergebnisse bleiben vom Abschalten unberührt.
