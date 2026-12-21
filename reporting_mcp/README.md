# datlaeuft mit ChatGPT Business verbinden

Der [erweiterte Lesemodus für MachMa!](DETAILS.md) ermöglicht zusätzlich fachliche Abfragen mit Einzeldaten. Die folgenden Schritte beschreiben den bisherigen Summenmodus. Für den [automatischen Tunnelstart und die Erneuerung der ChatGPT-Verbindung](../machma_mcp/BETRIEB.md) gibt es eine eigene Anleitung.

Der optionale Dienst beantwortet Fragen mit **unternehmensweiten Summen**. Das freigegebene Entra-Konto sieht damit auch Zahlen zu Aufträgen außerhalb seiner persönlichen datlaeuft-Ansicht. Nur ein Konto mit entsprechender Berechtigung eintragen. Das Plugin erhält keine Listen von Personen, Auftragsnummern, Freitexte, Adressen, Fotos oder Fehlertexte. Auch Summen können vertraulich sein. Die abgerufenen Zahlen werden an ChatGPT übermittelt.

| Frage | Bericht | Zählweise |
| --- | --- | --- |
| Wie viele offene Aufträge wurden vor mehr als 30 Tagen erfasst? | `commission_overview` | Alle Aufträge nach Status, einschließlich offener Aufträge mit hoher Priorität und solcher ohne Erfassungsdatum |
| Wie viele Aufträge haben Synchronisationsfehler? | `sync_overview` | ERP, Dokumente und Medien getrennt sowie die Zahl betroffener Aufträge ohne Doppelzählung |
| Wie viele Übertragungen sind seit mehr als 24 Stunden unerledigt? | `erp_queue` | Vorgänge in der ERP-Warteschlange nach Zustand und Alter, auch mehrere pro Auftrag |

Die ersten beiden Berichte schließen gelöschte Aufträge aus. „Offen“ bezeichnet den gespeicherten Status `open`. Das Alter bezieht sich auf den Erfassungszeitpunkt in UTC. Wann ein Auftrag zuletzt den Status gewechselt hat, ist dafür unerheblich. Die Warteschlange zählt unabhängig vom Auftragsstatus alle noch nicht erfolgreichen Vorgänge in den Zuständen `pending`, `processing` und `failed`.

## 1. Voraussetzungen und Grenzen

* Der Dienst läuft auf dem MariaDB-Host unter einem eigenen Linux-Konto. Er lädt weder Flask noch `instance/config.py`. Die Installation ändert weder uWSGI noch den vorhandenen Hintergrundworker.
* Benötigt werden Python ab 3.11 mit `venv`, systemd und MariaDB mit `unix_socket`. Für die Einrichtung sind lokale Administrationsrechte erforderlich. Das Einspielen des Pull Requests allein aktiviert keinen Zugang.
* Jeder Bericht liefert eine Zeile mit fest vorgegebenen Zählern. Es gibt keine Parameter, freie SQL-Abfragen oder Schreibfunktionen. Der Dienst verarbeitet höchstens eine Datenbankabfrage gleichzeitig und hält Ergebnisse 30 Sekunden im Arbeitsspeicher. Parallel eintreffende Abfragen erhalten bei belegtem Dienst eine Fehlermeldung.
* Nur der neue Dienst erhält 256 MiB Speicher und 25 % eines CPU-Kerns. MariaDB teilt sich weiterhin die Ressourcen mit datlaeuft. Vor der Freigabe auf einem repräsentativen Testbestand die Laufzeit messen. Bei Überschreitung des Fünf-Sekunden-Limits die Ausführungspläne prüfen. Große Tabellen können auch bei einer einzigen Ergebniszeile teuer sein.

## 2. Dienst installieren

Aus dem Stammverzeichnis des Repositorys mit einem normalen Administrationskonto ausführen. Für die Erstinstallation einen eigenen, noch freien Pfad verwenden. Die virtuelle Umgebung ist vom Webdienst getrennt.

```bash
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin datlaeuft_mcp
sudo install -d -o "$(id -un)" -m 0755 /opt/datlaeuft-mcp
python3 -m venv /opt/datlaeuft-mcp/venv
/opt/datlaeuft-mcp/venv/bin/python -m pip install -r reporting_mcp/requirements.txt
sudo install -d -m 0755 /opt/datlaeuft-mcp/reporting_mcp
sudo install -m 0644 reporting_mcp/{identity,reports,server}.py /opt/datlaeuft-mcp/reporting_mcp/
sudo chown -R root:root /opt/datlaeuft-mcp
sudo chmod -R a+rX,go-w /opt/datlaeuft-mcp
sudo install -m 0644 reporting_mcp/datlaeuft-mcp.service /etc/systemd/system/
```

## 3. MariaDB auf reinen Lesezugriff begrenzen

`setup.sql` setzt die Quelldatenbank `datlaeuft` voraus. Bei einem anderen Namen in einer lokalen Kopie nur die Präfixe `datlaeuft.commission` und `datlaeuft.erp_outbox_operation` anpassen. Vorher mit `SELECT @@socket, VERSION()` den Socket und die Version prüfen.

Die Einrichtung legt das getrennte Schema `datlaeuft_mcp` und zwei neue Konten an. Die drei Sichten gehören einem für Anmeldungen gesperrten Konto mit Leserechten auf die benötigten Quellspalten. Das Dienstkonto besitzt nur `SELECT` auf diesen Sichten und meldet sich über das gleichnamige Linux-Konto an. Es benötigt kein Datenbankpasswort. Es gelten zwei Verbindungen und ein MariaDB-Zeitlimit von fünf Sekunden pro Abfrage.

Einmalig auf dem Zielsystem ausführen. Bei Namenskonflikten anhalten. Die DDL-Anweisungen werden einzeln wirksam. Nach einem Fehler den Zwischenstand prüfen.

```bash
sudo mariadb < reporting_mcp/setup.sql
sudo mariadb -e "SHOW GRANTS FOR 'datlaeuft_mcp'@'localhost'"
sudo -u datlaeuft_mcp mariadb --protocol=socket datlaeuft_mcp -e "SELECT * FROM commission_overview"
sudo -u datlaeuft_mcp mariadb --protocol=socket datlaeuft_mcp -e "SELECT * FROM sync_overview"
sudo -u datlaeuft_mcp mariadb --protocol=socket datlaeuft_mcp -e "SELECT * FROM erp_queue"
```

Jede Abfrage muss genau eine Zeile mit Zahlen liefern. Als Gegenprobe muss die folgende Abfrage wegen fehlender Rechte scheitern. Sie fordert keine Datensätze an. Bei abweichendem Datenbanknamen diesen auch hier ersetzen.

```bash
sudo -u datlaeuft_mcp mariadb --protocol=socket -e "SELECT local_status FROM datlaeuft.commission LIMIT 0"
```

## 4. Microsoft Entra ID einrichten

Zwei getrennte App-Registrierungen im eigenen Mandanten verwenden. Die bestehende Anmeldung der Webanwendung bleibt unverändert.

1. Die [Berichts-API registrieren](https://learn.microsoft.com/en-us/entra/agent-id/secure-mcp-server-with-entra-id). Die Anwendungs-ID-URI auf die kanonische HTTPS-Adresse des Dienstes setzen, etwa `https://berichte.example.org/mcp`. Für die API die Zugriffstokenversion `requestedAccessTokenVersion` auf `2` setzen und genau die delegierte Berechtigung `Reports.Read` veröffentlichen.
2. Einen Webclient für das ChatGPT-Plugin registrieren. Die delegierte Berechtigung der Berichts-API zuweisen, die erforderliche Zustimmung erteilen und den Zugriff auf das vorgesehene Konto begrenzen. Die [exakte Rücksprungadresse aus der Plugin-Verwaltung](https://developers.openai.com/plugins/build/auth) übernehmen. Client-ID und Clientgeheimnis im OAuth-Dialog von ChatGPT hinterlegen. Das Geheimnis gehört weder auf den Berichtsserver noch ins Repository oder in eine Chatnachricht.
3. Mit `sudoedit /etc/datlaeuft-mcp.env` die folgende Datei außerhalb des Repositorys anlegen. Alle Beispielwerte ersetzen. `MCP_USER_ID` ist die Objekt-ID der freigeschalteten Person im Mandanten. Bei den beiden Anwendungen jeweils die Anwendungs-ID verwenden.

```ini
MCP_TENANT_ID=<Mandanten-ID>
MCP_API_ID=<Anwendungs-ID der Berichts-API>
MCP_CLIENT_ID=<Anwendungs-ID des Webclients>
MCP_USER_ID=<Objekt-ID der Person>
MCP_RESOURCE_URL=https://berichte.example.org/mcp
MCP_DB_SOCKET=/run/mysqld/mysqld.sock
```

Der Dienst prüft Signatur und Gültigkeit sowie Mandant, Aussteller, Ziel-API, Client, Benutzer und delegierte Berechtigung bei jedem Zugriff, auch auf zwischengespeicherte Ergebnisse. Er benötigt ausgehend HTTPS zu `login.microsoftonline.com` für öffentliche Signaturschlüssel.

## 5. Start und lokale Prüfung

```bash
sudo chmod 0600 /etc/datlaeuft-mcp.env
sudo systemd-analyze verify /etc/systemd/system/datlaeuft-mcp.service
sudo systemctl daemon-reload
sudo systemctl enable --now datlaeuft-mcp.service
sudo systemctl status datlaeuft-mcp.service
curl -i -X POST http://127.0.0.1:8765/mcp
curl -fsS http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp
```

Der erste HTTP-Aufruf muss `401` mit `WWW-Authenticate` liefern. Die Metadaten müssen die konfigurierte Ressource, den richtigen Mandanten und die freigegebenen Bereiche enthalten. Im Summenmodus sind dies `<MCP_RESOURCE_URL>/Reports.Read` und der OAuth-Bereich `offline_access` zur Token-Erneuerung. Bei Problemen `sudo journalctl -u datlaeuft-mcp.service -n 50` verwenden. Keine Zugangstoken oder Antwortinhalte protokollieren.

## 6. ChatGPT Business verbinden

Der Dienst lauscht ausschließlich auf `127.0.0.1:8765`. Für die private Anbindung die kanonische HTTPS-Adresse vom Tunnel-Host über einen lokalen TLS-Reverse-Proxy erreichbar machen. Die Adresse muss zum Zertifikat und zur Anwendungs-ID-URI passen. Den neuen Host nur intern auflösen und die folgenden beiden Pfade nur für den lokalen Tunnel-Client zulassen. Der öffentliche datlaeuft-Host und uWSGI benötigen dafür keine neue Route.

Beispiel für einen bestehenden internen Nginx-Serverblock mit TLS auf demselben Rechner. Der Block darf nicht über eine vorgeschaltete, öffentlich erreichbare Weiterleitung zugänglich sein.

```nginx
location ~ ^/(mcp|\.well-known/oauth-protected-resource/mcp)$ {
    allow 127.0.0.1;
    allow ::1;
    deny all;
    client_max_body_size 32k;
    proxy_set_header Host 127.0.0.1:8765;
    proxy_pass http://127.0.0.1:8765;
}
```

1. Einen [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) dem richtigen Business-Workspace und der richtigen Platform-Organisation zuordnen. Tunnel-Verwaltung und Plugin-Verwaltung haben getrennte Berechtigungen.
2. Den [Tunnel-Client](https://github.com/openai/tunnel-client) unter einem separaten Konto mit der kanonischen HTTPS-Adresse als HTTP-MCP-Ziel betreiben. Für die OAuth-Erkennung `MCP_OAUTH_TRUSTED_ORIGINS=https://login.microsoftonline.com` setzen. Den eingeschränkten Laufzeitschlüssel ausschließlich in der geschützten Umgebung des Tunnel-Clients hinterlegen. Mit `tunnel-client doctor` die Konfiguration überprüfen und den [Tunnel unter systemd aktivieren](../machma_mcp/BETRIEB.md#2-den-tunnel-beim-systemstart-aktivieren).
3. Als Business-Admin oder Inhaber unter **Plugins → + → Benutzerdefinierten MCP-Server hinzufügen** den Tunnel und OAuth mit dem registrierten Client auswählen. Für die Anmeldung auch `offline_access` anfordern. Zunächst privat testen. Nur die drei Berichte aktivieren.
4. Der Tunnel kann den OAuth-Ressourcenbezeichner umschreiben. Vor der Freigabe mit dem eigenen Mandanten prüfen, ob Entra die tatsächlich angeforderte Ressource akzeptiert. Wenn der umgeschriebene Wert bei Entra nicht zur Anwendungs-ID-URI passt, die Verbindung nicht freigeben. Als gesondert zu genehmigende Alternative unterstützt [ChatGPT eine direkte HTTPS-Verbindung](https://developers.openai.com/plugins/deploy/connect-chatgpt) mit der registrierten URL und demselben OAuth-Schutz. Dafür müssten genau die beiden oben aufgeführten Pfade am HTTPS-Proxy extern erreichbar sein. Die Tokenprüfung muss aktiv bleiben.
5. Mit dem zugelassenen Konto „Wie viele Aufträge sind offen?“ fragen und das Ergebnis mit der ersten Sicht vergleichen. Mit einem zweiten Konto muss die Anmeldung oder der Abruf scheitern. Prüfen, dass weder zusätzliche Parameter noch Schreibaktionen angeboten werden.

## Abschalten und Tests

Bei installiertem Tunneldienst zuerst `sudo systemctl disable --now machma-mcp-tunnel.service` ausführen. `sudo systemctl disable --now datlaeuft-mcp.service` stoppt den Zugriff und leert den Speicher des Dienstes. Bei dauerhafter Stilllegung die Plugin-Verbindung und den eigens dafür eingerichteten Tunnel deaktivieren sowie die Entra-Zuweisung entziehen. Bereits übermittelte Ergebnisse bleiben vom Abschalten unberührt.

Die Tests aus dem Stammverzeichnis mit der separaten Python-Umgebung ausführen. Der MariaDB-Test verwendet ein temporäres Datenverzeichnis mit synthetischen Datensätzen und ohne Netzwerk. Er benötigt die lokalen MariaDB-Serverwerkzeuge und läuft als normaler Benutzer. Ohne `MARIADB_BASEDIR` wird dieser Test übersprungen.

```bash
MARIADB_BASEDIR=/usr /opt/datlaeuft-mcp/venv/bin/python -m unittest -v reporting_mcp.test_server reporting_mcp.test_database
```
