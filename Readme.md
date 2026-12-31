# Urheberrecht und Lizenzabgrenzung

Copyright (c) 2026 Sebastian Bauhaus. Alle Rechte vorbehalten, soweit die anwendbaren Lizenzbedingungen und gesetzlichen Befugnisse dies zulassen.

Der [Copyright-Hinweis](COPYRIGHT.md) kennzeichnet die eigenen Projektbeiträge von Sebastian Bauhaus. Das Backend bindet unter anderem GPL-3.0-Bibliotheken ein; deren Rechte werden nicht eingeschränkt. Dieser Hinweis ist keine Freigabe für eine vollständig proprietäre Weitergabe des kombinierten Backends. Die bekannten Abhängigkeiten und die noch zu klärende Gesamtlizenz sind in [docs/licensing.md](docs/licensing.md) beschrieben.

# Installation

Für ChatGPT Business gibt es einen [optionalen Lesedienst für Auftrags- und Synchronisationszahlen](reporting_mcp/README.md). Er wird separat installiert und läuft unabhängig von uWSGI. Für bestehende MachMa!-Installationen beschreibt die [Betriebsanleitung](machma_mcp/BETRIEB.md) den Tunnelstart unter Ubuntu, die Erneuerung der ChatGPT-Anmeldung und die Sammelfreigabe.

```
git clone git@github.com:seb-bau/datlaeuft.git wattnu-test
python3 -m venv venv
pip install -r requirements.txt
sudo apt install -y uwsgi uwsgi-plugin-python3
nano uwsgi.ini
sudo nano /etc/systemd/system/wattnu-test.service
sudo systemctl daemon-reload
sudo nano /etc/systemd/system/wattnu-test-worker.service
sudo systemctl daemon-reload
nano instance/config.py
sudo apt install libpango-1.0-0 libharfbuzz0b libpangoft2-1.0-0 libharfbuzz-subset0
flask db upgrade
flask datlaeuft-seed-settings
flask datlaeuft-create-admin
flask datlaeuft-import-entra-users
flask datlaeuft-sync-buildings
flask datlaeuft-sync-company-codes
flask datlaeuft-sync-commission-types
flask datlaeuft-sync-object-directory
flask datlaeuft-sync-buildings
flask datlaeuft-sync-service-catalog
flask datlaeuft-sync-commissions
flask datlaeuft-sync-object-photos

```
In der Web-Auftragserfassung steht der Suchkontext „Garagen / Garagenverträge“ zur Verfügung. Unter Einstellungen → Wowiport wird `wowi.garage_use_unit_type_ids` als Array positiver Benutzungsart-IDs gepflegt, zum Beispiel `[101, 102]`. Maßgeblich ist die ID von `CurrentUseUnitType.UseUnitUsageType`, nicht die ID des zeitlichen Zuordnungssatzes `CurrentUseUnitType`. Der Standard `[]` liefert keine Garagentreffer. Geänderte ID-Zuordnungen wirken sofort auf bereits eingelesene Nutzungseinheiten.

Vor dem Backend-Start `flask db upgrade` ausführen und anschließend mit `flask datlaeuft-sync-object-directory` die Benutzungsarten der vorhandenen Nutzungseinheiten einlesen. Migration `91f3d7c5a2b8` ergänzt ID, Bezeichnung und Gültigkeitszeitraum sowie einen Index auf die Benutzungsart-ID. Der vollständige Objektabgleich und die Aktualisierung einzelner Nutzungseinheiten übernehmen diese Werte. Fehlt eine gültige Zuordnung, wird eine alte Klassifizierung gelöscht. Bei fehlender aktueller Zuordnung werden eindeutige, am heutigen Tag in Europe/Berlin gültige Einträge aus der Benutzungsarten-Historie verwendet.

Die Garagensuche findet Adresse, Mietername, Garagen-IdNum und Vertrags-IdNum, einschließlich kombinierter Eingaben. Sie zeigt die Garage vor den zugehörigen laufenden oder zukünftigen Verträgen, mit denselben Gültigkeitsregeln für Vertragspartner wie die bisherige Suche. Trefferverträge stehen vor anderen zugehörigen Verträgen, damit sie auch bei begrenzter Trefferzahl sichtbar bleiben. Garagen ohne Vertrag und die Garage selbst sind auswählbar. Historische Verträge sowie aktuell ungültige oder unbekannte Benutzungsarten werden nicht als Garagentreffer angeboten. Die Suche verwendet ausschließlich das lokale Objektverzeichnis und führt beim Tippen keine Wowiport-Abfragen aus.

Der separate Gebäudeabgleich `flask datlaeuft-sync-buildings` verwendet ebenfalls aktive Nutzungseinheiten als Auswahlgrundlage. Die früheren IdNum-Präfixfilter `20`/`00` und die Grenze `600` entfallen. Es werden ausschließlich Gebäude abgefragt; ausgegliederte Gebäude und Gebäude ohne aktive Nutzungseinheit bleiben ausgeschlossen.

Der Objektabgleich lädt sämtliche Wowiport-Antworten einschließlich Zuständigkeiten und Sachbearbeitern vor der Schreibphase. Dadurch bleiben beim Warten auf die Schnittstelle keine vom Abgleich gesetzten Schreibsperren bestehen. Der Import wird weiterhin gemeinsam am Ende des CLI-Befehls bestätigt. Während der Schreibphase sind vorübergehende Datenbanksperren möglich; große Erstabgleiche sollten deshalb in einem ruhigen Zeitfenster laufen.

Der Auftragsabgleich schreibt unveränderte Nutzungseinheiten nicht allein für einen neuen Sync-Zeitstempel zurück. Datenbankfehler bei Objekt- und Dokumentabrufen brechen die betroffene Auftragsverarbeitung ab, damit die vorhandene Webhook-Fehlerbehandlung die Transaktion zurücksetzt und das Ereignis mit Wartezeit erneut verarbeitet. Der ursprüngliche Datenbankfehler bleibt dabei erhalten.

Bei aktiven Mietverträgen erscheinen nur Vertragspartner, deren persönlicher Nutzungszeitraum am heutigen Tag gültig ist. Bei zukünftigen Verträgen gilt der Vertragsbeginn als Stichtag. Das betrifft Mietersuche, Ticket- und Auftragsanzeige, Kontaktdaten sowie die Auswahl von Rechnungsempfängern. Die ausdrücklich gewählte Vormietersuche verwendet das Vertragsende als Stichtag und nimmt keine bereits vorher ausgeschiedenen Partner auf. Vertrags- und Vertragspartnerabrufe umgehen den HTTP-Zwischenspeicher. Noch offene Mieterbenachrichtigungen prüfen ihre Empfänger vor einem erneuten Versand und entfernen inzwischen ausgeschiedene Personen.

Die Web-Auftragserfassung und die Auftragsdetailseite laden die bearbeitbaren Mieterkontakte separat live aus Wowiport. Dieser Kontaktkasten verwendet immer den heutigen Tag in Europe/Berlin als Stichtag für Vertrag, Vertragspartner und Person, auch bei vorausgewählten zukünftigen Verträgen. Er zeigt alle Festnetz- und Mobilnummern mit ihrer eigenen Kontaktweg-ID. Rufnummern ohne Adresszuordnung bleiben sichtbar. Bei adressgebundenen Nummern muss die konkret zugeordnete Anschrift aktuell gültig sein; nicht auflösbare Zuordnungen werden mit einem Hinweis auf unvollständige Daten ausgeblendet. Der Abruf verzögert das Rendern der Auftragsseite nicht.

Im Kontaktkasten können Sachbearbeiter mehrere Rufnummern mit einem Stern für den jeweiligen Auftrag bevorzugen. Bei der Erfassung wird die Auswahl mit dem Auftrag gespeichert, in der Detailansicht sofort und mit Eintrag im Auftragsverlauf. Die Zuordnung besteht aus Vertrags-, Personen- und Kontaktweg-ID im eigenen JSON-Feld `Commission.preferred_contact_refs`; sie ändert weder Wowiport-Stammdaten noch Standardnummern oder Kommentare. Beim Speichern wird live geprüft, ob die ausgewählten Nummern zum aktuellen Vertrag gehören und gültig sind. Gelöschte oder nicht mehr gültige Kontakte erhalten keine Markierung, auch wenn eine andere Nummer denselben Inhalt hat. Ein neuer oder duplizierter Auftrag übernimmt keine Auswahl automatisch.

`GET /api/commissions/<id>/contacts?contact_format=2` liefert zusätzlich je Person eine Liste `phones` mit `id`, `type_id`, `number`, `comment` und `is_preferred`. WattNu ab 1.8.9 (Build 90) hebt bevorzugte Nummern grün hervor und sortiert sie voran. Ohne den Formatparameter werden bevorzugte Rufnummern im vorhandenen Rollenfeld aufgelistet und bei passenden Hauptnummern zusätzlich im Kommentar gekennzeichnet. Dadurch sehen bereits installierte Apps die Hinweise nach dem nächsten erfolgreichen Kontaktabruf; Telefonnummern selbst bleiben unverändert wählbar. Bereits offline gespeicherte Daten aktualisieren sich erst bei der nächsten Synchronisierung. Diese Hinweise entstehen nur in der API-Antwort.

Vor dem Backend-Start `flask db upgrade` ausführen; die Migration `6e2c8a9b4d10` ergänzt das nullable JSON-Feld, bestehende Aufträge beginnen ohne Favoriten. Backend und Migration können vor dem App-Update ausgerollt werden. Die neue App bleibt mit älteren Backends und bereits vorhandenen Offline-Kontakten kompatibel.

Zum Ergänzen, Ändern und Löschen muss in OPENWOWI die Endpunktberechtigung „Personen schreiben/löschen“ freigeschaltet sein. Änderungen wirken unmittelbar auf den Personenstammsatz in Wowiport. Vor dem Schreiben werden die aktuelle Gültigkeit und bei bestehenden Nummern der zuvor geladene Stand erneut geprüft. Adressbindungen bleiben beim Bearbeiten erhalten; neue Nummern werden ohne Adressbindung angelegt. Kommentare enthalten automatisch Namen und Zeitpunkt des angemeldeten Benutzers. Löschungen erfolgen ohne vorherige Kommentaränderung in Wowiport und werden mit Benutzer, Zeitpunkt, Vertrags-, Personen- und Kontaktweg-ID sowie gelöschter Nummer im datlaeuft-Log und im AuditLog protokolliert. Bei gespeicherten Aufträgen erscheinen die Änderungen zusätzlich in deren Verlauf. Unbestätigte Schreibversuche werden nicht automatisch wiederholt; vor einem weiteren Versuch müssen die Kontakte neu geladen werden.

Nach dem Einspielen der Änderung lassen sich die lokalen Vertragspartner und die davon abgeleiteten Mieternamen bereits gespeicherter Aufträge gezielt aktualisieren:

```
flask datlaeuft-sync-contract-partners
```

Dieser Befehl lädt die Vertragspartner aus Wowiport vor der Schreibphase und aktualisiert den lokalen Vertragspartnerspiegel sowie die Mieternamen von Aufträgen zu aktuellen und zukünftigen Verträgen. Objektstammdaten, lokale Einstellungen und bestehende Rechnungsdokumente werden dabei nicht geändert. Der reguläre Objektabgleich aktualisiert diese Mieternamen ebenfalls. Bereits gespeicherte App-Daten benötigen anschließend eine erfolgreiche Online-Aktualisierung.

* Cron anlegen auf flask datlaeuft-sync-commissions, z.B.
```
cd /var/projects/wattnu-test && /var/projects/wattnu-test/venv/bin/flask datlaeuft-sync-commissions  >>/var/projects/wattnu-test/logs/datlaeuft-sync-commissions.log 2>&1
```
* uwsgi.ini
````
[uwsgi]
plugin = python3
chdir = /var/projects/wattnu-test
module = wsgi:app
home = /var/projects/wattnu-test/venv

master = true
processes = 2
threads = 2
enable-threads = true
single-interpreter = true
lazy-apps = true

http-socket = 0.0.0.0:8000
http-keepalive = true
listen = 128
so-keepalive = true

need-app = true
vacuum = true
die-on-term = true
thunder-lock = true

harakiri = 180
harakiri-verbose = true
max-requests = 1000
reload-on-rss = 512
worker-reload-mercy = 30

buffer-size = 65535
post-buffering = 8192
log-x-forwarded-for = true

````

* System unit main
````
[Unit]
Description=WattNu-Test uWSGI
After=network-online.target mariadb.service
Wants=network-online.target
Requires=mariadb.service

[Service]
Type=simple
User=edv
Group=edv
WorkingDirectory=/var/projects/wattnu-test
Environment=PATH=/var/projects/wattnu-test/venv/bin:/usr/bin
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=XDG_CACHE_HOME=/var/projects/wattnu-test/instance/.cache
ExecStart=/usr/bin/uwsgi --ini /var/projects/wattnu-test/uwsgi.ini
ExecReload=/bin/kill -HUP $MAINPID
Restart=always
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGTERM
UMask=0027
LimitNOFILE=65536
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
NoNewPrivileges=true
ReadWritePaths=/var/projects/wattnu-test/instance /var/projects/wattnu-test/logs

[Install]
WantedBy=multi-user.target
````
* System unit worker
````
[Unit]
Description=WattNu-Test Background-Worker
After=network-online.target mariadb.service wattnu-test.service
Wants=network-online.target
Requires=mariadb.service
PartOf=wattnu-test.service

[Service]
Type=simple
User=edv
Group=edv
WorkingDirectory=/var/projects/wattnu-test
Environment=PATH=/var/projects/wattnu-test/venv/bin
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=XDG_CACHE_HOME=/var/projects/wattnu-test/instance/.cache
ExecStart=/var/projects/wattnu-test/venv/bin/flask --app wsgi:app datlaeuft-worker --poll-seconds 10
Restart=always
RestartSec=5
UMask=0027
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
NoNewPrivileges=true
ReadWritePaths=/var/projects/wattnu-test/instance /var/projects/wattnu-test/logs

[Install]
WantedBy=multi-user.target

````

# Aktualisierungen und Datenbankmigrationen

Vor einer Datenbankmigration den Webdienst und den Hintergrundworker stoppen. Auch geplante Synchronisationsbefehle während der Migration pausieren, damit deren offene Transaktionen keine Tabellenänderungen blockieren. MariaDB bleibt dabei gestartet.

Nach dem Aktualisieren des Anwendungscodes in der aktivierten Python-Umgebung ausführen:

```bash
flask db upgrade
flask db current
```

Webdienst, Worker und geplante Synchronisationen erst wieder starten, wenn das Upgrade erfolgreich beendet wurde.

Die Freigabemigration `a3c5e7f9b1d2` kann nach einem Abbruch erneut ausgeführt werden. Sie ergänzt nur fehlende Spalten, Indizes und Fremdschlüssel; bereits gespeicherte Benutzerzuordnungen und Freigaben bleiben erhalten. Nach einem Sperr-Timeout und anschließendem Fehler wegen einer bereits vorhandenen Spalte zuerst die korrigierte Anwendungsversion einspielen und dann `flask db upgrade` erneut ausführen. Es müssen dafür keine Spalten gelöscht oder Migrationsstände manuell umgestellt werden.

# Tägliche Wowiport-Pause

Unter **Einstellungen → Wowiport** lassen sich Beginn, Ende und Zeitzone der Pause festlegen. Voreingestellt sind täglich **04:55 bis 05:10 Uhr deutscher Ortszeit**. Das entspricht im Winter 03:55 bis 04:10 UTC und im Sommer 02:55 bis 03:10 UTC. Die Zeitzone des Servers ist dabei unerheblich. Bei einem ganzjährig festen UTC-Termin kann direkt UTC gewählt werden. Gleiche Anfangs- und Endzeiten deaktivieren die Pause. Ein früheres Ende als der Beginn bedeutet eine Pause über Mitternacht.

Die Pause gilt für `datlaeuft-worker`, `datlaeuft-process-erp-work` und `datlaeuft-ai-worker`. Die Worker prüfen die Uhrzeit vor dem Übernehmen weiterer Aufgaben. Bereits begonnene Einzelaufgaben dürfen samt Folgeanfragen zu Ende laufen. Der Beginn sollte daher etwas vor dem vermuteten Wartungsfenster liegen. Ab der eingestellten Endzeit nehmen die Worker wartende Aufgaben automatisch wieder auf. Die Pause verbraucht keine Zustellversuche.

Die Verarbeitung von Wowiport-Webhooks, ERP-Aufträgen, Vorgangsinformationen, mobilen Vorgangs- und Statusmeldungen, Mieterbenachrichtigungen per E-Mail und SMS, Ticketantworten und der Ticket-KI wartet. Unter anderem laufen Terminmails, Push-Nachrichten, DMS-Aufgaben und die Heartbeats weiter. Der Empfang von Webhooks, manuelle Zugriffe aus Web und App sowie separat per Cron gestartete Abgleiche haben eigene Ausführungswege und bleiben unverändert.

Nach dem Einspielen den Webdienst und beide Worker neu starten. Spätere Änderungen in den Einstellungen gelten ab der nächsten Arbeitsrunde.

# Worker-Diagnose

Der Hintergrund-Worker begrenzt OPENWOWI-Anfragen einschließlich Anmeldung und Token-Erneuerung auf 10 Sekunden Verbindungsaufbau und 60 Sekunden ohne Antwortdaten. Schreibanfragen werden bei Verbindungsfehlern oder Zeitüberschreitungen nicht unmittelbar erneut gesendet; die vorhandenen Warteschlangen behandeln den Fehler.

Nach 120 Sekunden innerhalb eines Arbeitsschritts protokolliert der Worker `worker_step_slow` mit dem Namen des Schritts und dem Stacktrace des ausführenden Threads. Diese Diagnose läuft unabhängig vom blockierten Schritt und beendet ihn nicht. In Graylog nach `worker_step_slow`, `worker_step_failed`, `worker_iteration_failed` oder `mobile_delivery_failed` suchen. Eine langsame vollständige Batch-Verarbeitung kann ebenfalls diese Diagnose auslösen.

Der Health-Heartbeat wird weiterhin höchstens einmal pro Minute und nur bei tatsächlichem Fortschritt geschrieben, jetzt auch zwischen den Arbeitsschritten. Unerwartete Fehler einer Arbeitsrunde werden protokolliert; die Datenbanksitzung wird freigegeben und nach dem Poll-Intervall beginnt eine neue Runde.

# Rechnungszuständigkeit und Anschreiben

Nach dem Update die oben beschriebene Datenbankmigration ausführen. Bestehende Rechnungen erhalten ihren Ersteller als zuständigen Benutzer. Neue Rechnungen, einschließlich Stornorechnungen und Rechnungen aus Angeboten, starten ebenfalls mit ihrem Ersteller als zuständigem Benutzer.

Die Rechnungsübersicht zeigt standardmäßig die eigene Zuständigkeit. Sachbearbeiter bezeichnet den Ersteller; Zuständig bezeichnet die aktuelle Bearbeitung. Beide Angaben und der Status lassen sich unabhängig filtern. Die Dashboard-Kachel „Meine Rechnungen“ öffnet die eigenen Entwürfe und festgeschriebenen Rechnungen.

Die Zuständigkeit kann auch nach der Festschreibung geändert werden. Zur Auswahl stehen aktive Administratoren und Benutzer mit der Berechtigung „Rechnungen bearbeiten“. Die Benachrichtigung läuft über die vorhandene E-Mail-Warteschlange des Hintergrundworkers. Der gewählte E-Mail-Versanddienst und die öffentliche Anwendungsadresse müssen wie für andere System-E-Mails eingerichtet sein.

Unter Einstellungen → Rechnungen lassen sich Überschrift und Text für Anschreiben vorbelegen. Die aufgeführten Platzhalter werden beim Erzeugen der PDF mit den Rechnungsdaten gefüllt. Im Overlay kann das Anschreiben pro Rechnung angepasst, als gemeinsame PDF mit Rechnung und Anlagen geprüft, gespeichert und entfernt werden. Es verwendet die gespeicherten Rechnungsdaten und steht schon im Entwurf zur Verfügung.

Ein eigener Briefbogen kann unter Buchwerke → Rechnungs- und Angebotseinstellungen hinterlegt werden. Ohne eigenen Briefbogen gilt das vorhandene Geschäftspapier des Buchwerks. Name und E-Mail des Sachbearbeiters stammen vom Ersteller; seine Telefonnummer kann in der Benutzerverwaltung gepflegt werden. Ohne persönliche Telefonnummer wird die Telefonnummer des Rechnungsausstellers verwendet.

Administratoren können unter Einstellungen → Rechnungen → Aufbau und Gestaltung bearbeiten das vollständige HTML- und CSS-Layout der Anschreiben ändern. Anschrift, Kontaktangaben, Überschrift, Text, Fußzeile, Seitenränder und Abstände lassen sich entfernen, ergänzen oder verschieben. Der Standard gibt keine zusätzliche Absenderzeile aus; bei Bedarf steht dafür der Platzhalter `sender_line` zur Verfügung. Die verfügbaren Platzhalter und ein Beispiel für optionale Elemente werden im Editor angezeigt. Grafiken und Schriften lassen sich über Daten-URLs einbinden.

Die PDF-Vorschau prüft auch ungespeicherte Layoutänderungen, wahlweise mit Beispieldaten oder den Daten und dem Geschäftspapier einer gespeicherten Rechnung. „Standard wiederherstellen“ ersetzt das gespeicherte Layout durch die mitgelieferte Vorlage. Layoutänderungen gelten für anschließend erzeugte PDFs; bereits für den Systemversand gespeicherte Fassungen bleiben erhalten.

Die gemeinsame PDF stellt das Anschreiben vor die Rechnung und erhält die eingebettete ZUGFeRD-Datei. Die festgeschriebene Originalrechnung bleibt unverändert. Beim Vormerken zum E-Mail-Versand wird die gemeinsame PDF fest gespeichert, sodass spätere Änderungen am Anschreiben den vorbereiteten Versand nicht verändern.

Für den Duplexdruck wird nach einem Anschreiben mit ungerader Seitenzahl eine Leerseite eingefügt. Eine Rechnung mit ungerader Seitenzahl erhält ebenfalls eine Leerseite, wenn manuelle Anhänge oder Arbeitsnachweise folgen. Ohne diese Anlagen endet die PDF direkt mit der Rechnung.

Der Versanddialog bietet „Versand per Poststelle“, „Versand per E-Mail“ mit frei eingebbarer E-Mail-Adresse und „Kein Versand“. Die Archivierung erfolgt bei jeder Auswahl. Die Poststellenoption setzt automatisch die DMS-Versandmarkierung und verwendet die persönliche Paperwork-Zuordnung für Unterschrift und Freigabe. Die Rechnung wird nach der Bestätigung durch d.velop abgeschlossen. Der Versand ins Mieterportal wird nicht mehr angeboten.

Unter Buchwerke → Rechnungs- und Angebotseinstellungen → Automatische Rechnungsempfänger können mehrere E-Mail-Adressen hinterlegt werden. Bei jedem Abschluss einer eigenen Rechnung über den Versanddialog erhalten diese Ansprechpartner unabhängig vom Versandweg eine Rechnungskopie. Entscheidend ist das Buchwerk des belasteten Mieters: Stellt die GmbH einer eG eine Rechnung für deren Mieter aus, gelten die Empfänger der eG. Der Versanddialog zeigt diese Empfänger an. Die eigene E-Mail-Vorlage „Rechnung: Automatischer Versand an Buchwerk-Ansprechpartner“ enthält Mietername, Mietvertrag, Anschrift sowie Name, E-Mail und Telefon des versendenden Sachbearbeiters und ist wie die anderen E-Mail-Vorlagen anpassbar.

„ohne Anhänge versenden/archivieren“ lässt Arbeitsnachweise und manuelle PDF-Anhänge bei allen Empfängern und im Archiv weg. Das Anschreiben und die eingebettete ZUGFeRD-Datei bleiben enthalten. Die Auswahl wird dauerhaft an der Rechnung gespeichert und gilt auch bei späteren Änderungen am Anschreiben oder erneuter PDF-Erzeugung. „Nur Rechnung als PDF anzeigen“ öffnet unabhängig davon eine Ansicht ohne Anschreiben und Anhänge.

Die Auftragsprüfung zeigt Administratoren und Vorarbeitern mit Prüfberechtigung die offenen Prüfaufträge aller Ersteller. Prüfgrund und mehrere Sachbearbeiter lassen sich gemeinsam filtern; Sachbearbeiter bezeichnet hier den Ersteller des Auftrags. Die Auswahl wird wie in der Ticketansicht pro Benutzer und Browser-Tab gespeichert und beim erneuten Aufruf wiederhergestellt. Bearbeitungsaktionen werden nach den jeweiligen Einzelberechtigungen angeboten.

# Weiterbelastungen aus Fremdrechnungen

Für Weiterbelastungen gibt es unter Buchwerke → Rechnungs- und Angebotseinstellungen die eigene Liste „Automatische Empfänger für Weiterbelastungen“. Beim Abschluss erhalten ausschließlich diese Ansprechpartner das Mieteranschreiben mit der Fremdrechnung, unabhängig vom Versandweg. Maßgeblich ist das Buchwerk des belasteten Mieters. Die neue Liste startet leer; Rechnungsempfänger werden nicht übernommen und nicht als Ersatz verwendet. Ohne Einträge gibt es keine automatischen Kopien für Weiterbelastungen. Beim Einspielen `flask db upgrade` ausführen (Migration `4e8c6a9d2b71`) und die gewünschten Adressen je Buchwerk eintragen. Bereits vorgemerkte E-Mails behalten ihre gespeicherten Empfänger.

Nach dem Update `flask db upgrade` ausführen. Die Migration `9d53f8b2c160` ergänzt eine eigene Tabelle für Fremdrechnungsdaten; bestehende Rechnungen, Nummern und PDFs bleiben erhalten. Weiterbelastungen verwenden den gemeinsamen Bearbeitungsvorgang mit dem Typ `external_charge`. Eine eigene Ausgangsrechnung, ZUGFeRD-Datei oder Nummer aus dem Rechnungsnummernpool wird dafür nicht erzeugt.

Unter Rechnungswesen → Rechnungen und Weiterbelastungen startet „Weiterbelastung erfassen“ die Mietvertragsauswahl. Auch eG-Buchwerke mit gesperrter eigener Rechnungserstellung können Mieteranschreiben ausstellen. Briefbogen, Absender, Zahlungsdaten und automatische Kopieempfänger richten sich nach dem Buchwerk des Mieters. Zuständigkeit und Übersicht sind mit eigenen Rechnungen gemeinsam nutzbar.

Die Fremdrechnung kann als PDF hochgeladen oder mit ihrer DMS-Dokumentennummer übernommen werden. Unter Archiv/DMS → Dokumentarten → DMS-Import für Weiterbelastungen einrichten ordnet ein Administrator die Eigenschaften für Rechnungssteller, Fremdrechnungsnummer, Rechnungsdatum, Gesamtbetrag und optionales Leistungsdatum zu. Alle Zuordnungen sind optional. Der Import akzeptiert Dokumente jeder Kategorie, übernimmt vorhandene lesbare Einzelwerte und lässt andere Felder leer. Er überschreibt keine bereits gespeicherten manuellen Rechnungsangaben. Insbesondere dient die Partnerreferenz beziehungsweise Rechnungsnummer des Kreditors als Fremdrechnungsnummer, nicht die Nummer aus dem Eingangsbuch.

Unvollständige Entwürfe können gespeichert werden. Vor der Freigabe müssen Original-PDF, Rechnungssteller, Fremdrechnungsnummer, Rechnungsdatum, Originalbetrag, Belastungsbetrag und Anlass vorliegen. Original- und Belastungsbetrag werden getrennt gespeichert. Der Belastungsbetrag darf den Originalbetrag nicht überschreiten. Mehrere Vorgänge können dieselbe Fremdrechnung referenzieren; weitere Zuordnungen werden mit Mieter, Betrag und Status angezeigt.

Nach „Für Anschreiben freigeben“ sind die Rechnungsdaten gesperrt. Die Sachbearbeitung verwendet den bisherigen Mieteranschreiben- und Versandablauf. Das Anschreiben nennt Fremdfirma, Rechnungsnummer, Rechnungsdatum und den konkreten Belastungsbetrag; bei Teilbeträgen wird dies ausdrücklich ausgewiesen. Die Fremdrechnung bleibt immer als Anlage enthalten, auch bei einer technisch übermittelten Auswahl ohne Anhänge. E-Mail-Vorlagen für Weiterbelastungen und automatische Kopien lassen sich getrennt anpassen.

PDF und übernommene Daten werden lokal festgehalten. DMS-ID, Hostname und Repository der Quelle bleiben getrennt von den DMS-IDs der erzeugten Versandfassungen. Für Archivierung und Poststelle die neue Dokumentart „Weiterbelastung“ unter Archiv/DMS konfigurieren. Die neue Dokumentart verwendet die vorhandene Versionierungs- und Versandwarteschlange; die eingelesene Fremdrechnung wird im DMS weder verändert noch durch das Mieteranschreiben ersetzt. Noch nicht versendete Vorgänge können mit Begründung zurückgenommen werden, solange keine Übergabe läuft; dabei wird keine GmbH-Stornorechnung erstellt.

# Vormieter bei der Rechnungserstellung

Vor dem Anlegen eines Rechnungsentwurfs schränkt „In Vormietern suchen“ die Mietvertragssuche auf Verträge ein, die vor weniger als einem Kalenderjahr beendet wurden. Das Datum genau ein Jahr zuvor ist ausgeschlossen; am 29. Februar gilt der 28. Februar des Vorjahres als Stichtag. Verträge mit heutigem Vertragsende und zukünftige Verträge gehören nicht zu dieser Auswahl. Die Jahresgrenze wird auch beim Anlegen eines Entwurfs geprüft. Die Auswahl bleibt beim Öffnen des Vertrags und beim Anlegen des Entwurfs erhalten. Das lokale Objektverzeichnis importiert ehemalige Mietverträge und deren Vertragspartner nur innerhalb dieser Jahresgrenze und hält sie für normale Auftragssuchen inaktiv. Ältere bereits vorhandene Datensätze bleiben für bestehende Bezüge erhalten und werden nicht erneut als Stammdaten übernommen. Nach dem Einspielen den regulären Objektabgleich ausführen oder dessen nächsten Lauf abwarten.

Bei einer Mieterbelastung zeigt „Wer soll belastet werden?“ aktuelle und zulässige ehemalige Verträge der gewählten Wohnung gemeinsam an. Der Kontaktabruf verwendet für Vormieter das von Wowiport gelieferte Vertragsende, auch wenn der Vertrag noch nicht im lokalen Verzeichnis vorliegt. Neu gewählte ältere Verträge werden serverseitig abgewiesen. Bereits gespeicherte Belastungszuordnungen können weiterhin abgerechnet werden, wenn der Vertrag später aus dem Jahreszeitraum herausfällt. „Beauftragten Mieter belasten“ ist in neuen Backend-Aufträgen vorausgewählt, sobald ein eindeutiger Empfänger verfügbar ist. Eine bewusste abweichende Auswahl bleibt bei Formularfehlern und erneutem Laden desselben Objekts erhalten. Bei einem Objektwechsel gilt wieder die Voreinstellung; bei mehreren Vertragsparteien ist eine eindeutige Auswahl erforderlich.

Unter „Rechnung erstellen“ können Sie auch Aufträge markieren, bei denen die erforderliche Mieterzuordnung noch fehlt. Nach „Ausgewählte Aufträge übernehmen“ öffnet sich „Wer soll belastet werden?“. Dafür genügt die Rechnungsberechtigung. Der Dialog gruppiert die Vertragspartner nach Mietvertrag und zeigt aktuelle, ehemalige und künftige Verträge der Wohnung mit ihrem Zeitraum. Bei einem gemeinsamen Vertrag bestimmt die ausgewählte Person den Namen und die Anschrift für die direkte Rechnung oder das Mieteranschreiben. Die Zahlungsdaten stammen aus dem Mietvertrag.

Mit „Entwurf anlegen“ werden Zuordnung und Entwurf zusammen gespeichert. Abbrechen lässt den Auftrag unverändert. Der Kontakt vor Ort bleibt erhalten. Bei einer gemeinsamen Rechnung müssen Buchwerk, Belastungsvertrag und Empfänger übereinstimmen. Bereits zugeordnete Empfänger können im Rechnungsdialog nicht geändert werden.

Fehlt der dafür ausgewählte Vertrag im lokalen Verzeichnis, prüft die Anwendung bei Direktrechnungen die gespeicherte Zuordnung für den Zahlungsabruf und das Festschreiben erneut in Wowiport. Für Vormieter bleibt auch in diesem Fall nur die Überweisung verfügbar.

Der bereits zugeordnete Vormietervertrag bleibt im Rechnungsentwurf nach Name oder Vertragsnummer auffindbar. Er kann dort erneut ausgewählt werden, um aktuelle Kontaktanschriften und Vertragspartner aus Wowiport zu übernehmen. Die Freigabe gilt für den gebundenen Vertrag und öffnet keinen allgemeinen Zugriff auf andere inaktive Verträge. Kontakt- und Zahlungsdaten lassen sich trotz des Vertragsendes abrufen; die bisherigen Buchwerk- und Bearbeitungsgrenzen bleiben erhalten.

Die Anschrift wird bei der Auswahl aus den Personendaten in Wowiport übernommen und an der Rechnung gespeichert. Sie wird nicht automatisch durch Daten eines Nachmieters ersetzt. Zahlungsinformationen werden über die konkrete Vertrags-ID geladen.

Für Vormieter und bereits ausgeschiedene Vertragsparteien gilt in Rechnung und Mieteranschreiben ausschließlich Überweisung. Das Backend prüft Vertragsende, lokalen Aktivstatus und die hinterlegten Nutzungszeiträume der ausgewählten Person. Ein von Wowiport weiterhin als aktiv gemeldetes SEPA-Mandat wird dabei ignoriert. Für beendete Verträge werden keine SEPA-Zahlungsmodalitäten abgerufen; geliefert wird ausschließlich die Überweisungs-IBAN aus den Vertragsdaten. Fehlt diese, kann das Mieteranschreiben erst nach Klärung der Daten erstellt werden. Aktuelle Mietverträge behalten die bisherige Zahlungsartenprüfung.

Auch manuell übermittelte SEPA-Angaben werden für Vormieter abgewiesen. Alte SEPA-Entwürfe zeigen Überweisung ohne übernommene Einzugs-IBAN und laden die korrekten Vertragsdaten neu. Gespeicherte SEPA-Mieteranschreiben müssen erneut mit Überweisungsdaten gespeichert werden, bevor sie erzeugt oder versendet werden können. Festgeschriebene Originalrechnungen bleiben unverändert; ein neuer Versand einer alten Vormieterrechnung ohne bestätigte Überweisungsdaten wird gesperrt und verlangt eine Prüfung beziehungsweise Rechnungskorrektur. Die Sperre gilt auch für vorgemerkte E-Mail- und DMS-Übergaben. Ändern sich Zahlungsdaten nach dem Speichern des Mieteranschreibens, muss es vor dem Versand erneut geprüft und gespeichert werden.

# Freie Zeitbuchungen bearbeiten und löschen

Administratoren finden im Menüpunkt „Freie Zeiten“ eine nach Benutzer, Leistungsdatum und Text filterbare Übersicht freier Zeitbuchungen. Dort können sie auch ältere Buchungen anderer Benutzer löschen, unabhängig von der App-Freigabe und Änderungsfrist. Auftrags- und Prüfzeiten werden in dieser Ansicht nicht angeboten und können über diesen Löschweg nicht verändert werden.

Unter Einstellungen → Zeiterfassung erlaubt „Eigene freie Zeitbuchungen in der App bearbeiten und löschen erlauben“ diese Aktionen in WattNu. Die Funktion ist anfangs deaktiviert. Die optionale Änderungsfrist beträgt 0 beziehungsweise leer für unbegrenzt oder X Tage bis einschließlich zum X. Kalendertag nach der ursprünglichen Erfassung in Europe/Berlin. Maßgeblich ist `created_at`; Bearbeitungen, ein anderes Leistungsdatum und neue Notizen setzen die Frist nicht zurück. Administratoren sind im Backend von dieser App-Frist ausgenommen.

Die App erhält Freigabe und Frist über `allow_free_time_changes` und `free_time_change_days` in `/api/mobile/config`. Änderungen erfolgen über `PATCH /api/my-time/free/{id}`, Löschungen über `DELETE /api/my-time/free/{id}`. Beide Endpunkte erlauben ausschließlich eigene freie Buchungen und prüfen die aktuelle Einstellung und Frist bei jeder Anfrage. Auch mobile Administratoren erhalten dort keinen Zugriff auf fremde Buchungen. Der Admin-Löschweg ist separat mit Administratorberechtigung und CSRF-Schutz versehen. Bestehende Leistungspositionen dürfen bei einer Korrektur beibehalten werden, auch wenn sie inzwischen deaktiviert wurden; ein Wechsel ist nur zu aktuell freigegebenen Leistungspositionen möglich.

Das Audit-Protokoll enthält bei Löschungen (`time.free.delete`) den ausführenden Benutzer, den Eigentümer, die Leistungsposition, das Leistungsdatum, die ursprüngliche Erfassung, Dauer und Notiz sowie die Herkunft „backend“ oder „mobile“. Änderungen (`time.free.update`) dokumentieren den vorherigen und den neuen Stand. Der Protokolleintrag bleibt nach dem Löschen der Buchung erhalten. Die Einstellungen verwenden den bestehenden Einstellungsspeicher; eine Datenbankmigration ist nicht erforderlich. Zuerst das Backend bereitstellen und konfigurieren, anschließend die passende WattNu-Version verwenden.

# Nachträgliche Zeiterfassung

Unter Einstellungen → Zeiterfassung bleibt die Freigabe neuer Zeiten auf abgeschlossenen Aufträgen erhalten. Zusätzlich kann eine Anzahl von Tagen nach Abschluss hinterlegt werden (`time.completed_commission_days`). Leer oder 0 bedeutet unbegrenzt und bewahrt das bisherige Verhalten. Bei X Tagen sind neue Einträge bis einschließlich zum X. Kalendertag nach dem Abschluss in Europe/Berlin erlaubt. Das Leistungsdatum verlängert die Frist nicht. Bei begrenzter Freigabe benötigen abgeschlossene Aufträge ein Abschlussdatum; wieder geöffnete Aufträge unterliegen der Abschlussfrist nicht. Bestehende Rechte für das Lesen, Ändern und Löschen erfasster Zeiten bleiben erhalten.

Die mobile Konfiguration überträgt die Frist als `completed_commission_time_days`; ältere Konfigurationen ohne diesen Wert gelten für die App als unbegrenzt. Die aktualisierte App prüft die zwischengespeicherte Einstellung auch beim Offline-Erfassen. Beim Übertragen entscheidet das Backend anhand seiner aktuellen Einstellung und des aktuellen Kalendertags; nach Fristablauf abgewiesene lokale Einträge bleiben zur Prüfung erhalten. Bereits bestätigte Offline-Operationen sind auch nach Ablauf weiterhin wiederholbar und erzeugen keine doppelten Zeiten.

Die Frist wird nur bei der Zeiterfassung aus vorhandenem Abschlussdatum und Konfiguration berechnet. Dafür sind keine zusätzlichen ERP-Abfragen, Auftragslisten-Abfragen, Zeitgeber oder Hintergrundläufe erforderlich. Zuerst das Backend bereitstellen, danach die App aktualisieren. Eine Datenbankmigration ist nicht erforderlich.

# Webhooks

URL: https://example.com/webhooks/wowiport
3x Webhook (Vorgang, Auftrag, Nachricht)
Bearer

# API-Key
* Alle Buchwerke verwenden
* Alle Ticketquellen (damit die Infos aus beliebigen Tickets gelesen werden können)
* Berechtigungen:
  * Auftragswesen ändern/lesen
  * Ausstattungsgruppen und -elemente bearbeiten
  * Belegsystem Ausgangsrechnung lesen
  * Belegsystem Bewegungsdaten lesen
  * Belegsystem Buchungsvorgang erfassen
  * Belegsystem EIngangsrechnung erfassen
  * Belegsystem Stammdaten lesen
  * Dokumente ändern
  * Dokumente lesen
  * Objektbilder ändern
  * Objektbilder lesen
  * Objektdaten
  * Personen lesen
  * Ticket ändern
  * Tickt lesen
  * Vertragsdaten mit personenbezogenen Details
  * Vertragsdaten ohne personenbezogene Details

Dateien vorerst auf Blacklist stellen, damit alle Typen erlaubt sind.

Dies ist ein Testsatz in der README-Datei von datlaeuft.


# Auftragsstatus mit Wowiport abgleichen

Vor der Wiederholung einer Annahme, Ablehnung, Stornierung, Abschlussmeldung oder Rechnungserwartung liest der Worker den aktuellen Auftrag direkt aus Wowiport. Stimmen die Auftrags-ID, die Auftragsnummer, der Handwerker und der Zielstatus überein, bestätigt er den Schritt lokal. Die Historie enthält dann `reconciled_status_id`. Der nächste ausstehende Schritt kann anschließend verarbeitet werden. Auch fehlgeschlagene Einträge aus früheren Versionen werden beim nächsten fälligen Versuch geprüft.

Bei Auftragserstellungen sowie Foto- und Dateiuploads speichert der Worker das erfolgreiche ERP-Ergebnis vor dem lokalen Abschluss. Datenbankkonflikte beim Abschluss wiederholen nur die lokale Verbuchung. Bleibt der Konflikt nach drei Versuchen bestehen, verwendet auch der nächste Worker-Lauf die gespeicherten ERP- und Dokument-IDs, ohne die erfolgreiche ERP-Aktion erneut auszuführen. Geänderte Zuordnungen erfordern eine manuelle Prüfung; auch dabei bleibt das Ergebnis für den erneuten Versuch erhalten.

Bei widersprüchlichen Angaben zeigt **Synchronisierung → ERP-Aufträge** den Hinweis **Prüfung erforderlich** an. Nach der Klärung lässt sich der Abgleich über **Erneut versuchen** starten. Bei vorübergehenden Verbindungsfehlern wiederholt der Worker die Prüfung automatisch. Das Update betrifft Backend und Worker. Es benötigt keine Datenbankmigration.

# Synchronisierung und Health

Die Sync-Übersicht, die zugehörige Dashboard-Kachel, `/health`, `/health/prtg` und `/api/mobile/delivery-issues` werten die letzten 20 Tage aus. Die Grenze liegt genau 480 Stunden vor der Abfrage in UTC und zählt noch mit. Die Auswahl gilt vor dem Zählen, der Altersberechnung und der Seiteneinteilung. Der Worker-Status einschließlich `/health/live` bleibt zeitlich unbeschränkt. Die Warteschlangen, Wiederholungen und gespeicherten Konflikte bleiben erhalten.

Bei mobilen Berichten zählt der Erfassungszeitpunkt jedes Eintrags. Ein erneuter Upload verlängert den Zeitraum nicht. Undatierte Einträge bleiben unberücksichtigt. Ein Benutzer zählt einmal, wenn mindestens ein Gerät oder Backend-Bericht eine aktuelle Meldung enthält. Bei Auftragskonflikten zählt die letzte Ablehnung.

Bei Webhooks zählt der Empfang, bei Warteschlangen mit Erstellungsdatum die Anlage des Eintrags. Für Auftragsfehler werden ERP-Vorgang, Dokumente und Medien getrennt ausgewertet. Für Einträge ohne eigenen Fehlerzeitpunkt dienen die vorhandenen Abgleichs- oder Bearbeitungszeiten als Näherung. Bei Versandaufträgen ohne Erstellungszeit wird der verfügbare Versand- oder Wiederholungstermin verwendet. Damit bleiben gerade fehlgeschlagene Versuche auch während der Wartezeit sichtbar.

Vor dem Update von Backend und Worker `flask db upgrade` ausführen. Die Migration `2abeb89e30d6` ergänzt den Fehlerzeitpunkt des Dokumentabgleichs. Für bestehende Fehler wird bis zum nächsten Abgleich der letzte Dokumentabgleich oder ersatzweise der Auftragsabgleich verwendet.

# WattNu: Synchronisierung und ungelesene Zusatzinfos

Stornierte Aufträge bleiben für berechtigte Benutzer in der mobilen Auftragsliste unter „Alle Status“ und „Storniert“ lesbar. Fachliche Änderungen an stornierten Aufträgen werden abgewiesen; sichtbare Zusatzinformationen dürfen weiterhin als gelesen bestätigt werden. Gelöschte Aufträge, entfernte Zuordnungen und noch nicht freigegebene Aufträge anderer Benutzer bleiben geschützt. Die Zähler für ungelesene Infos verwenden dieselben Sichtbarkeitsregeln.

Unter „Einstellungen“ → „Mitteilungen“ kann WattNu alle bisherigen Zusatzinfos als gelesen markieren. Die Aktion benötigt eine Serververbindung und bestätigt nach Rückfrage den Lesestatus für den angemeldeten Benutzer auf allen Geräten. `POST /api/process-infos/read-all` erfasst nur aktuelle Nachrichtenversionen der eigenen sichtbaren Aufträge, einschließlich stornierter Aufträge, und liefert den aktuellen Zähler sowie die bestätigten Nachrichten-IDs und Versionen zurück. Neue oder später geänderte Zusatzinfos bleiben ungelesen. Die App aktualisiert Zähler und lokale Lesemarkierungen erst nach erfolgreicher Serverantwort; ungesendete Buchungen und Dateien bleiben erhalten.

Beim Laden von Offline-Daten unterscheidet das Backend zwischen einem nicht mehr zugänglichen Auftrag (`commission_unavailable`) und einem nicht verfügbaren Unterbereich (`resource_unavailable`). WattNu kann dadurch veraltete Ladeaufträge beenden, ohne lokale Zeitbuchungen, Fotos oder andere ungesendete Eingaben zu verlieren. Buchungsversuche für stornierte Aufträge erhalten `commission_closed`; der lesbare Auftrag bleibt erhalten.

Eine verspätete mobile Ablehnung (`POST /api/commissions/{id}/reject`) eines inzwischen stornierten, weiterhin sichtbaren Auftrags wird als überholt bestätigt. Ablehnungsgrund, Benutzer und Vorgangs-ID werden in der Auftragshistorie gespeichert. Historieneintrag und Erfolgsbeleg werden in derselben Transaktion geschrieben; Wiederholungen derselben Vorgangs-ID erzeugen keinen weiteren Eintrag. Der Auftrag bleibt storniert, und es entstehen weder eine neue ERP-Statusänderung noch eine Ablehnungsbenachrichtigung. Zuerst das Backend und danach WattNu aktualisieren. Die aktualisierte App überträgt bereits mit `commission_closed` blockierte Ablehnungen beim nächsten Start oder manuellen Wiederholen erneut und entfernt sie erst nach einer Serverbestätigung. Dafür ist keine Datenbankmigration erforderlich.

Für die automatische Bereinigung bereits gespeicherter Ladefehler zuerst das Backend und danach WattNu 1.8.3 (Build 82) einspielen. Die App prüft vorhandene Fehler bei aktiver Verbindung erneut. Nicht mehr erforderliche Ladeaufträge werden entfernt; echte Übertragungsprobleme und fachliche Konflikte bleiben zur Prüfung sichtbar. Änderungen und gelöste Probleme ersetzen den alten Gerätebericht bei der nächsten Meldung, ohne die Drosselung für unveränderte Berichte abzuwarten. Ein manuelles Leeren des App-Speichers ist für diese Bereinigung nicht erforderlich.

Synchronisierungsberichte neuer WattNu-Versionen ergänzen je Eintrag `requests` mit Methode, API-Pfad und optionalem `http_status`. Query-Parameter, Fragmente und Anfrageinhalte werden nicht als Anfragedetails gespeichert. Pro Eintrag werden höchstens 20 unterschiedliche Anfragen übertragen; `total_requests` nennt die vollständige Anzahl. Unbekannte HTTP-Statuswerte älterer Warteschlangen bleiben leer. Die Synchronisierungsübersicht zeigt diese Angaben unter „Technische Details“ und bleibt mit älteren Berichten kompatibel. Ein fehlgeschlagener Sammelabruf erscheint als `POST /api/mobile/offline-data`; betroffene Datenbereiche werden zusätzlich ohne erfundenen Einzelstatus aufgeführt.

Das Backend speichert abgewiesene mobile Vergleichsstände zusätzlich unabhängig vom Gerätebericht. Unter „Synchronisierung → Serverseitig erfasste Auftragskonflikte“ sind App-Vergleichsstand, Serverstand bei Ablehnung und relevante übermittelte Änderungen einsehbar. Abweichende Felder werden markiert. Details zu Bereinigung, Bestätigungsstatus und Bereitstellung stehen in [docs/mobile-sync-conflicts.md](docs/mobile-sync-conflicts.md).

`POST /api/mobile/offline-data` weist ungültige Datenbereiche einzeln mit Status 400 und Code `invalid_resource` in `items` ab. Gültige Datenbereiche desselben Aufrufs werden weiter geladen; die Berechtigungen und die Liste erlaubter Abrufpfade gelten weiterhin. Ungültige Anfragehüllen und mehr als 30 Datenbereiche werden weiterhin als gesamte Anfrage abgewiesen. Zuerst das Backend, danach die neue WattNu-Version bereitstellen. Bereits gespeicherte Berichte werden erst bei einer erneuten Meldung des jeweiligen Geräts um die zusätzlichen Angaben ergänzt; eine Datenbankmigration ist nicht erforderlich.

# E-Mail-Versand über SMTP oder Mailgun

Unter Einstellungen → E-Mail lässt sich der Versanddienst zwischen SMTP-Server und Mailgun-API wählen. Bestehende Installationen verwenden weiterhin SMTP. Für Mailgun die Versanddomain, den dafür berechtigten API-Schlüssel und die passende Region (EU, US oder AU) eintragen. Der API-Schlüssel ist als geheime Einstellung maskiert; ein leeres Eingabefeld behält den gespeicherten Schlüssel bei. SMTP-Server und SMTP-Port werden bei ausgewählter Mailgun-API nicht benötigt. Die vorhandene Absenderadresse gilt für beide Versanddienste.

Beide Debug-Einstellungen greifen vor der Übergabe an den ausgewählten Versanddienst. Die allgemeine Debug-Adresse leitet alle E-Mails ausschließlich an diese Adresse um und hat Vorrang. Die Debug-Adresse für externe Handwerker fängt nur deren E-Mails ab. In Debug-Mails werden sämtliche ursprünglichen To-, CC-, BCC-, Resent- und Empfangsbestätigungs-Empfänger entfernt. Ist die Debug-Konfiguration ungültig oder nicht lesbar, wird nicht versendet. PDF-Anhänge, Kalenderdateien und HTML-/Text-Inhalte werden über die Mailgun-MIME-Schnittstelle übertragen. Rechnungs-E-Mails behalten die Sachbearbeiter-Kopie; im Debug-Modus wird auch diese umgeleitet und der echte Rechnungsabschluss nicht als versendet markiert.

Es gibt keinen automatischen Wechsel von Mailgun auf SMTP. Bei einem unklaren Versandstatus, etwa nach einer unterbrochenen Übertragung, muss vor erneutem Versand in Mailgun geprüft werden, ob die Nachricht bereits angenommen wurde. Für die neuen E-Mail-Einstellungen ist keine Datenbankmigration und kein Wowiport-Abgleich nötig.

# Weiterbelastungen löschen

Benutzer mit der Berechtigung „Rechnungen bearbeiten“ können Weiterbelastungen über „Weiterbelastung löschen“ auch nach Freigabe, Versand oder Rücknahme entfernen. Maßgeblich ist die interne Rechnungsnummer: Sobald ein Vorgang eine Nummer aus dem Rechnungsnummern-Pool hat, ist das Löschen gesperrt, auch bei einem Entwurf. Die Nummer der Fremdrechnung steht separat und verhindert das Löschen einer Weiterbelastung nicht.

Beim Löschen werden die lokalen Daten und zugehörigen lokalen Rechnungs-/Anhangsdateien entfernt. Vorgemerkte E-Mails werden verworfen und noch offene DMS-Aufträge abgebrochen. Während ein Worker gerade versendet oder an das DMS übergibt, muss dessen Abschluss abgewartet werden. Bereits archivierte DMS-Dokumente, ursprüngliche Fremdrechnungen im DMS und das Löschprotokoll bleiben erhalten. Andere Weiterbelastungen derselben Fremdrechnung bleiben bestehen.

# Persönliche Durchwahl in Rechnungen und Angeboten

Neue Rechnungen und Stornorechnungen verwenden die persönliche Telefonnummer der zuständigen Sachbearbeitung; ohne Zuständigkeit wird die erstellende Person verwendet. Angebote verwenden die persönliche Telefonnummer der erstellenden Person. Fehlt bei der maßgeblichen Person eine Durchwahl oder enthält sie nur Leerzeichen, gilt weiterhin die im Dokument hinterlegte Buchwerksnummer beziehungsweise die Telefonnummer des Buchwerks.

Die Nummer erscheint in den Standard-PDF-Layouts unter „Telefon“ und in der Vorschau. Rechnungen verwenden dieselbe Nummer auch in den ZUGFeRD-/E-Rechnungsdaten (BT-42). Individuelle Rechnungs- und Angebotslayouts können die Nummer über `{{ seller_phone }}` ausgeben. Bereits erzeugte, festgeschriebene PDFs werden nicht nachträglich geändert. Es ist keine neue Datenbankmigration nötig; die persönliche Telefonnummer muss im Benutzerkonto hinterlegt beziehungsweise aus Wowiport synchronisiert sein.

# Administrator-Mail bei gelöschten Weiterbelastungen

Unter Einstellungen → E-Mail die „Administrator-E-Mail für DMS-Löschung von Weiterbelastungen“ hinterlegen. Beim Löschen einer Weiterbelastung mit nachweislich archiviertem DMS-Dokument und gültiger DMS-Dokumentnummer wird eine E-Mail an diese Adresse vorgemerkt. Sie enthält die DMS-Dokumentnummern, soweit verfügbar Server und Repository sowie Fremdrechnungsreferenz, Empfänger und ausführende Person. Mehrere Archivversionen desselben DMS-Dokuments werden zusammengefasst. Auch bestätigte ältere Archivnummern werden berücksichtigt.

Die Anwendung besitzt keine DMS-Löschberechtigung, fordert keine zusätzlichen Rechte an und führt keine DMS-Löschung aus. Die E-Mail erläutert dies und fordert den Administrator zur manuellen Löschung der aufgeführten Weiterbelastungsdokumente auf. Die ursprüngliche eingelesene Fremdrechnung ist davon ausgenommen. Ohne Archivierung oder ohne gültige DMS-Nummer entsteht keine E-Mail; allein eine DMS-Quelle an der Fremdrechnung reicht nicht aus.

Für archivierte Vorgänge mit DMS-Nummer verhindert eine fehlende oder ungültige Administrator-Adresse die Löschung. Benachrichtigung und lokale Löschung werden gemeinsam in einer Datenbanktransaktion gespeichert. Die bestehende E-Mail-Warteschlange versendet die Nachricht anschließend auch dann, wenn der Weiterbelastungseintrag bereits gelöscht ist, und behandelt Versandfehler wie andere System-E-Mails. SMTP/Mailgun und die Debug-Einstellungen gelten weiterhin. Es ist keine neue Datenbankmigration und kein Wowiport-Abgleich nötig.

# Persönliches Dashboard

Über „Dashboard anpassen“ kann jeder Benutzer seine verfügbaren Kacheln ein- und ausblenden. Die Reihenfolge bleibt fest. Die Einstellungen werden im Benutzerkonto gespeichert und gelten auch nach einer erneuten Anmeldung oder auf einem anderen Gerät. „Auf Standard zurücksetzen“ stellt die bisherigen Standardumfänge wieder her.

Kacheln mit Benutzerbezug bieten „Nur ich“, „Ausgewählte Benutzer“ und „Alle sichtbaren Vorgänge“. Beim Wechsel zu „Ausgewählte Benutzer“ ist die eigene Person vorausgewählt und kann anschließend abgewählt werden. Eine bereits gespeicherte Abwahl bleibt beim erneuten Öffnen erhalten. Für „Rechnungen in Zuständigkeit“ können beispielsweise die eigene Person und die Stellvertretung gemeinsam ausgewählt werden. Maßgeblich ist die Zuständigkeit der Rechnung, nicht deren Ersteller. Bei Aufträgen gilt der zuständige Sachbearbeiter, bei ausstehenden Freigaben der vorgesehene Freigeber und bei Zeit- und Materialbuchungen der buchende Mitarbeiter. Wowiport-Zuordnungen werden für importierte Aufträge und Tickets berücksichtigt. Mindestbestand und Synchronisierungsprobleme bleiben Gesamtübersichten.

Beim Öffnen einer Kachel übernimmt die Zielliste deren Benutzerumfang. Gespeicherte Listen- und Tabellenfilter werden dabei nicht eingespielt oder überschrieben. Änderungen in einer Zielliste ändern keine Dashboard-Einstellungen. Zeit- und Materialkacheln zählen passende offene Buchungen des Prüfworkflows; die Prüfliste gruppiert diese nach Leistungsposition. Eine Prüfentscheidung betrifft weiterhin die vollständige Leistungsposition, auch wenn sie Buchungen weiterer Mitarbeiter enthält. Berechtigungen zum Anzeigen, Bearbeiten und Freigeben gelten unverändert.

Beim Einspielen die bestehende Aktualisierungsanleitung einschließlich `flask db upgrade` beachten. Die Migration `5d9a3b7c1e82` ergänzt das Feld für Dashboard-Einstellungen; bestehende Benutzer starten ohne persönliche Anpassungen.

# Prüfer in der Verkehrssicherung

Alle aktiven, nicht gesperrten Benutzer können Prüfaufträge erhalten, auch ohne ERP-Handwerker-ID. Das gilt für einzelne Aufträge, feste Prüfer und Vertretungen in Prüfgruppen sowie für Spielplätze. Wer eine Prüfung zugewiesen bekommt, kann sie in WattNu ohne zusätzliche Verwaltungsrechte bearbeiten und abschließen.

Bei einer zuständigen Abteilung hat die manuelle Zuordnung der Wowiport-Person Vorrang. Andernfalls muss die Personen-ID genau einem aktiven, nicht gesperrten Benutzer entsprechen. Kann die Anwendung die Zuständigkeit nicht eindeutig ermitteln, nutzt sie den hinterlegten Ersatzprüfer. Für reguläre Handwerkeraufträge gelten die bisherigen Voraussetzungen.

# Feste Prüfobjekte in Prüfgruppen

Unter Verkehrssicherung → Prüfgruppen zeigt „Prüfobjekte“ die vollständige Objektliste der Gruppe. Über „Objekte hinzufügen“ lassen sich einzelne Objekte, alle passenden Nutzungseinheiten eines oder mehrerer Gebäude, die Objekte ausgewählter Wirtschaftseinheiten oder der gesamte aktuelle Bestand übernehmen. Nutzungsart und Belegung schränken die Auswahl einmalig ein. Auch beim Import von CSV- oder Excel-Dateien werden übergeordnete Objekte einmalig aufgelöst. Die Änderungen werden mit „Prüfgruppe speichern“ wirksam. Um die Prüfebene zu wechseln, zuerst alle Objekte entfernen.

Neue Objekte und spätere Belegungswechsel ändern die Liste nicht. Die Tabelle zeigt aktuelle Stammdaten. Nicht mehr verfügbare Objekte bleiben gekennzeichnet und erhalten bis zur erneuten Verfügbarkeit keine neuen Prüfaufträge. Bestehende Prüfaufträge bleiben bei einer Änderung der Liste erhalten. Der Export enthält alle gefilterten Treffer über sämtliche Seiten in der gewählten Sortierung. Die Häkchen dienen der Auswahl zum Entfernen.

## Umstellung bestehender Prüfgruppen

Vor dem Einspielen die Bearbeitung der Prüfgruppen, den Objektabgleich und die Auftragserzeugung anhalten und die Datenbank sichern. Anschließend vor dem Start der neuen Version `flask db upgrade` ausführen. Maßgeblich ist der lokale Objektbestand zum Zeitpunkt der Umstellung.

Migration `91dc2b8aef37` berechnet die bisherige Objektvorschau jeder regulären Prüfgruppe einschließlich deaktivierter Gruppen und leerer Ergebnisse. Sie übernimmt die ermittelten ERP-IDs auf der jeweiligen Prüfebene und liest sie zur Kontrolle erneut ein. Bei einer Abweichung bricht die Migration ab. Die Protokollausgabe nennt Gruppen-ID, Anzahl und Prüfebene. Spielplatzpläne und bestehende Prüfaufträge bleiben unverändert.

Ein Downgrade überführt die festen Objekte in explizite Einschlusslisten. Die früheren dynamischen Auswahlregeln können nur aus der Sicherung wiederhergestellt werden.

# Prüfgruppen löschen

Unter Verkehrssicherung → Prüfgruppen kann eine Testgruppe über „Löschen“ entfernt werden. Die Aktion steht auch im Bearbeitungsformular zur Verfügung und erfordert die Berechtigung zum Verwalten der Verkehrssicherung. Nach der Bestätigung werden die Gruppe, ihre Objektauswahl und alle vollständig unbearbeiteten Prüfaufträge gemeinsam gelöscht. Auch automatisch als verpasst markierte Prüfaufträge können entfernt werden, wenn sie noch nicht bearbeitet wurden. Prüfdetailpläne und Prüfzeitpläne bleiben erhalten.

Enthält die Gruppe bereits bearbeitete Prüfungen, Fotos, Mängel, Protokolle, Zeitbuchungen oder verknüpfte Prüfaufträge, wird die gesamte Löschung abgebrochen. Die Gruppe kann weiterhin deaktiviert werden. Die Löschung wird mit Gruppennamen und Anzahl der entfernten Prüfaufträge protokolliert. Es ist keine Datenbankmigration erforderlich.

# Push-Mitteilungen für Prüfaufträge

Neue und geänderte Prüfaufträge erzeugen keine Push-Mitteilungen. Das gilt auch für automatische und manuelle Prüferzuweisungen sowie die gesammelte Spielplatzzuweisung. Die beiden Mitteilungstypen werden weder als globale Standardwerte noch in den Benutzereinstellungen oder der Push-Einstellungs-API angeboten. Frühere Einstellungen können sie nicht wieder aktivieren; bereits vorgemerkte oder zur Wiederholung anstehende Nachrichten werden bei der Verarbeitung verworfen.

Push-Mitteilungen für dringende Sicherheitsmängel bleiben mit ihren bisherigen Einstellungen verfügbar. Die Auftragserzeugung, die Zuordnung und die Bereitstellung der Prüfaufträge über die API bleiben erhalten. Es ist keine Datenbankmigration erforderlich.

# Prüfdetailplan direkt veröffentlichen

„Version veröffentlichen“ übernimmt die aktuellen Planangaben, den Änderungshinweis und sämtliche Prüfpunkte aus dem Entwurfsformular. Ein vorheriger Klick auf „Entwurf speichern“ ist nicht erforderlich. Auch importierte Zeilen und die Planvorgabe für „Nicht vorhanden“ werden übernommen.

Speichern und Veröffentlichen erfolgen gemeinsam. Bei ungültigen Eingaben bleibt die Version ein Entwurf; die eingegebenen Angaben und Planzeilen bleiben zur Korrektur im Formular sichtbar. Bereits veröffentlichte Versionen und bestehende Prüfergebnisse werden nicht überschrieben. Es ist keine Datenbankmigration erforderlich.
