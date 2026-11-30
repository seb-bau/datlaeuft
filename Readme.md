# Installation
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

# Worker-Diagnose

Der Hintergrund-Worker begrenzt OPENWOWI-Anfragen einschließlich Anmeldung und Token-Erneuerung auf 10 Sekunden Verbindungsaufbau und 60 Sekunden ohne Antwortdaten. Schreibanfragen werden bei Verbindungsfehlern oder Zeitüberschreitungen nicht unmittelbar erneut gesendet; die vorhandenen Warteschlangen behandeln den Fehler.

Nach 120 Sekunden innerhalb eines Arbeitsschritts protokolliert der Worker `worker_step_slow` mit dem Namen des Schritts und dem Stacktrace des ausführenden Threads. Diese Diagnose läuft unabhängig vom blockierten Schritt und beendet ihn nicht. In Graylog nach `worker_step_slow`, `worker_step_failed`, `worker_iteration_failed` oder `mobile_delivery_failed` suchen. Eine langsame vollständige Batch-Verarbeitung kann ebenfalls diese Diagnose auslösen.

Der Health-Heartbeat wird weiterhin höchstens einmal pro Minute und nur bei tatsächlichem Fortschritt geschrieben, jetzt auch zwischen den Arbeitsschritten. Unerwartete Fehler einer Arbeitsrunde werden protokolliert; die Datenbanksitzung wird freigegeben und nach dem Poll-Intervall beginnt eine neue Runde.

# Rechnungszuständigkeit und Anschreiben

Nach dem Update die oben beschriebene Datenbankmigration ausführen. Bestehende Rechnungen erhalten ihren Ersteller als zuständigen Benutzer. Neue Rechnungen, einschließlich Stornorechnungen und Rechnungen aus Angeboten, starten ebenfalls mit ihrem Ersteller als zuständigem Benutzer.

Die Rechnungsübersicht zeigt standardmäßig die eigene Zuständigkeit. Sachbearbeiter bezeichnet den Ersteller; Zuständig bezeichnet die aktuelle Bearbeitung. Beide Angaben und der Status lassen sich unabhängig filtern. Die Dashboard-Kachel „Meine Rechnungen“ öffnet die eigenen Entwürfe und festgeschriebenen Rechnungen.

Die Zuständigkeit kann auch nach der Festschreibung geändert werden. Zur Auswahl stehen aktive Administratoren und Benutzer mit der Berechtigung „Rechnungen bearbeiten“. Die Benachrichtigung läuft über die vorhandene E-Mail-Warteschlange des Hintergrundworkers. SMTP und die öffentliche Anwendungsadresse müssen wie für andere System-E-Mails eingerichtet sein.

Unter Einstellungen → Rechnungen lassen sich Überschrift und Text für Anschreiben vorbelegen. Die aufgeführten Platzhalter werden beim Erzeugen der PDF mit den Rechnungsdaten gefüllt. Im Overlay kann das Anschreiben pro Rechnung angepasst, als gemeinsame PDF mit Rechnung und Anlagen geprüft, gespeichert und entfernt werden. Es verwendet die gespeicherten Rechnungsdaten und steht schon im Entwurf zur Verfügung.

Ein eigener Briefbogen kann unter Buchwerke → Rechnungs- und Angebotseinstellungen hinterlegt werden. Ohne eigenen Briefbogen gilt das vorhandene Geschäftspapier des Buchwerks. Name und E-Mail des Sachbearbeiters stammen vom Ersteller; seine Telefonnummer kann in der Benutzerverwaltung gepflegt werden. Ohne persönliche Telefonnummer wird die Telefonnummer des Rechnungsausstellers verwendet.

Administratoren können unter Einstellungen → Rechnungen → Aufbau und Gestaltung bearbeiten das vollständige HTML- und CSS-Layout der Anschreiben ändern. Anschrift, Kontaktangaben, Überschrift, Text, Fußzeile, Seitenränder und Abstände lassen sich entfernen, ergänzen oder verschieben. Der Standard gibt keine zusätzliche Absenderzeile aus; bei Bedarf steht dafür der Platzhalter `sender_line` zur Verfügung. Die verfügbaren Platzhalter und ein Beispiel für optionale Elemente werden im Editor angezeigt. Grafiken und Schriften lassen sich über Daten-URLs einbinden.

Die PDF-Vorschau prüft auch ungespeicherte Layoutänderungen, wahlweise mit Beispieldaten oder den Daten und dem Geschäftspapier einer gespeicherten Rechnung. „Standard wiederherstellen“ ersetzt das gespeicherte Layout durch die mitgelieferte Vorlage. Layoutänderungen gelten für anschließend erzeugte PDFs; bereits für den Systemversand gespeicherte Fassungen bleiben erhalten.

Die gemeinsame PDF stellt das Anschreiben vor die Rechnung und erhält die eingebettete ZUGFeRD-Datei. Die festgeschriebene Originalrechnung bleibt unverändert. Beim Vormerken zum E-Mail-Versand wird die gemeinsame PDF fest gespeichert, sodass spätere Änderungen am Anschreiben den vorbereiteten Versand nicht verändern.

Der Versanddialog bietet „Nur in d.velop archivieren“, „Per E-Mail-Versenden“ mit frei eingebbarer E-Mail-Adresse und „Kein Versand (nur Druck)“. Poststelle und Mieter-App bleiben optionale Zusatzaktionen. Eine reine Archivierung wird nach der Bestätigung durch d.velop abgeschlossen.

Unter Buchwerke → Rechnungs- und Angebotseinstellungen → Automatische Rechnungsempfänger können mehrere E-Mail-Adressen hinterlegt werden. Bei jedem Abschluss über den Versanddialog erhalten diese Ansprechpartner unabhängig vom Versandweg eine Rechnungskopie. Entscheidend ist das Buchwerk des belasteten Mieters: Stellt die GmbH einer eG eine Rechnung für deren Mieter aus, gelten die Empfänger der eG. Der Versanddialog zeigt diese Empfänger an. Die eigene E-Mail-Vorlage „Rechnung: Automatischer Versand an Buchwerk-Ansprechpartner“ enthält Mietername, Mietvertrag, Anschrift sowie Name, E-Mail und Telefon des versendenden Sachbearbeiters und ist wie die anderen E-Mail-Vorlagen anpassbar.

„ohne Anhänge versenden/archivieren“ lässt Arbeitsnachweise und manuelle PDF-Anhänge bei allen Empfängern und im Archiv weg. Das Anschreiben und die eingebettete ZUGFeRD-Datei bleiben enthalten. Die Auswahl wird dauerhaft an der Rechnung gespeichert und gilt auch bei späteren Änderungen am Anschreiben oder erneuter PDF-Erzeugung. „Nur Rechnung als PDF anzeigen“ öffnet unabhängig davon eine Ansicht ohne Anschreiben und Anhänge.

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


# WattNu: Synchronisierung und ungelesene Zusatzinfos

Stornierte Aufträge bleiben für berechtigte Benutzer in der mobilen Auftragsliste unter „Alle Status“ und „Storniert“ lesbar. Fachliche Änderungen an stornierten Aufträgen werden abgewiesen; sichtbare Zusatzinformationen dürfen weiterhin als gelesen bestätigt werden. Gelöschte Aufträge, entfernte Zuordnungen und noch nicht freigegebene Aufträge anderer Benutzer bleiben geschützt. Die Zähler für ungelesene Infos verwenden dieselben Sichtbarkeitsregeln.

Unter „Einstellungen“ → „Mitteilungen“ kann WattNu alle bisherigen Zusatzinfos als gelesen markieren. Die Aktion benötigt eine Serververbindung und bestätigt nach Rückfrage den Lesestatus für den angemeldeten Benutzer auf allen Geräten. `POST /api/process-infos/read-all` erfasst nur aktuelle Nachrichtenversionen der eigenen sichtbaren Aufträge, einschließlich stornierter Aufträge, und liefert den aktuellen Zähler sowie die bestätigten Nachrichten-IDs und Versionen zurück. Neue oder später geänderte Zusatzinfos bleiben ungelesen. Die App aktualisiert Zähler und lokale Lesemarkierungen erst nach erfolgreicher Serverantwort; ungesendete Buchungen und Dateien bleiben erhalten.

Beim Laden von Offline-Daten unterscheidet das Backend zwischen einem nicht mehr zugänglichen Auftrag (`commission_unavailable`) und einem nicht verfügbaren Unterbereich (`resource_unavailable`). WattNu kann dadurch veraltete Ladeaufträge beenden, ohne lokale Zeitbuchungen, Fotos oder andere ungesendete Eingaben zu verlieren. Buchungsversuche für stornierte Aufträge erhalten `commission_closed`; der lesbare Auftrag bleibt erhalten.

Für die automatische Bereinigung bereits gespeicherter Ladefehler zuerst das Backend und danach WattNu 1.8.3 (Build 82) einspielen. Die App prüft vorhandene Fehler bei aktiver Verbindung erneut. Nicht mehr erforderliche Ladeaufträge werden entfernt; echte Übertragungsprobleme und fachliche Konflikte bleiben zur Prüfung sichtbar. Änderungen und gelöste Probleme ersetzen den alten Gerätebericht bei der nächsten Meldung, ohne die Drosselung für unveränderte Berichte abzuwarten. Ein manuelles Leeren des App-Speichers ist für diese Bereinigung nicht erforderlich.
