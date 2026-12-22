# MachMa! nach dem Update in Betrieb nehmen

Diese Anleitung gilt für eine vorhandene Installation mit Microsoft Entra ID und dem [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). Der Tunnel und seine Zuordnung zum Workspace bleiben erhalten. Für die Erstinstallation gelten die [Grundkonfiguration](../reporting_mcp/README.md), der [Detailmodus](../reporting_mcp/DETAILS.md) und die [Einrichtung des Schreibdienstes](README.md).

## 1. Dienste gemeinsam aktualisieren

Die folgenden Befehle setzen den bisherigen Lesedienst `machma-mcp.service` in `/var/projects/machma-mcp` und den Schreibdienst im aktualisierten Checkout der Webanwendung voraus. Bei der Grundinstallation heißen die Entsprechungen `datlaeuft-mcp.service` und `/opt/datlaeuft-mcp`. Die Namen und Pfade vorab mit der lokalen Installation abgleichen. Nur bei bereits aktivierter Verkehrssicherung den Schreibdienst und seinen Socket einbeziehen.

Offene Karten vorher abschließen oder verwerfen. Ein Neustart löscht Entwürfe. Im Installationsverzeichnis des Schreibdienstes den freigegebenen Stand einschließlich `app`, `machma_mcp` und `reporting_mcp` gemeinsam einspielen. Bei getrennt installiertem Lesedienst aus diesem Stand auch die gemeinsamen Module und die Karte kopieren. Die bestehenden Umgebungsdateien und Schalter für den Schreibbetrieb bleiben erhalten.

**Bei aktiviertem Detailmodus** vor dem Wechsel auf den Katalog mit Prüfarten die [bestehenden Gerätesichten aktualisieren](../reporting_mcp/DETAILS.md#bestehende-gerätesichten-aktualisieren). Der Schritt gleicht die Spaltenrechte und beide Sichten mit dem neuen Katalog ab. Bei versionierten Installationen die Module in das neue Release kopieren und das wirksame `WorkingDirectory` des Lesedienstes prüfen.

```bash
reader=machma-mcp.service
directory=/var/projects/machma-mcp
sudo systemctl stop machma-mcp-write.socket machma-mcp-write.service "$reader"
sudo install -m 0644 reporting_mcp/{identity,server,catalog}.py "$directory/reporting_mcp/"
sudo install -d -m 0755 "$directory/machma_mcp/core"
sudo install -m 0644 machma_mcp/core/{contract.py,gateway.py,approval.html} "$directory/machma_mcp/core/"
sudo systemctl enable --now "$reader" machma-mcp-write.socket
curl --noproxy '*' --retry 8 --retry-connrefused --retry-delay 3 -fsS http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp
```

Der Socket startet den Schreibdienst beim ersten Zugriff. Für den reinen Lesebetrieb genügen die Module des Lesedienstes, bei Bedarf die aktualisierten Sichten und der Neustart des Lesedienstes. Die Metadaten müssen die kanonische HTTPS-Adresse, den richtigen Entra-Mandanten, die freigegebenen API-Bereiche und `offline_access` enthalten. Ein anonymer POST an `/mcp` muss weiterhin HTTP 401 liefern.

## 2. Den Tunnel beim Systemstart aktivieren

Die Vorlage ist für Ubuntu mit systemd ab 249, curl und dem [OpenAI-Tunnel-Client](https://github.com/openai/tunnel-client) vorgesehen. Prüfen, ob bereits ein Dienst für dieselbe Tunnel-ID existiert. Nur einen Startweg verwenden. Eine manuell laufende Instanz vor der Umschaltung beenden. Den vorhandenen TLS-Proxy für den automatischen Start einrichten und die bisherige interne HTTPS-Adresse beibehalten.

Das Beispiel verwendet die geprüfte, für Systembenutzer ausführbare Programmdatei `/usr/local/bin/tunnel-client` außerhalb eines Home-Verzeichnisses. Die Option `--control-plane.api-key=file:…` muss in `tunnel-client run --help` unterstützt werden. Die Anleitung geht von einem HTTP-Ziel aus. Zusätzliche Einstellungen eines bisher interaktiv gewählten Profils, etwa für einen ausgehenden Proxy oder die Region, bei Bedarf in die Dienstkonfiguration übernehmen.

Die beiden Dateien einmalig mit Eigentümer root und Modus 0600 vorbereiten. Bestehende Werte beibehalten.

```bash
for file in /etc/machma-mcp-tunnel.env /etc/machma-mcp-tunnel.key
do
    sudo test -e "$file" || sudo install -o root -g root -m 0600 /dev/null "$file"
done
sudo chmod 0600 /etc/machma-mcp-tunnel.{env,key}
sudoedit /etc/machma-mcp-tunnel.env
sudoedit /etc/machma-mcp-tunnel.key
```

In die Umgebungsdatei die bisherigen Werte einsetzen. Die Zieladresse ist die interne HTTPS-Adresse des MCP-Servers auf dem Tunnel-Host.

```ini
CONTROL_PLANE_TUNNEL_ID=tunnel_<bestehende-ID>
MCP_SERVER_URL=https://berichte.example.org/mcp
```

Die Schlüsseldatei enthält ausschließlich den eingeschränkten Laufzeitschlüssel für diesen Tunnel, ohne Variablennamen oder Anführungszeichen. systemd stellt ihn dem separaten Dienstkonto mit `LoadCredential` bereit. Entra-Geheimnisse und Administrationsschlüssel gehören nicht in diesen Dienst.

Im Repository die Vorlage mit dem tatsächlichen Dienstnamen und dem absoluten Programmpfad installieren.

```bash
(
    set -eu
    reader=machma-mcp.service
    client=/usr/local/bin/tunnel-client
    test -x "$client"
    directory=$(mktemp -d)
    unit=$directory/machma-mcp-tunnel.service
    trap 'rm -f -- "$unit" && rmdir "$directory"' EXIT
    sed -e "s|@READER_SERVICE@|$reader|g" -e "s|@TUNNEL_CLIENT@|$client|g" \
        machma_mcp/machma-mcp-tunnel.service.in > "$unit"
    sudo systemd-analyze verify "$unit"
    sudo install -m 0644 "$unit" /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now machma-mcp-tunnel.service
    systemctl is-enabled machma-mcp-tunnel.service
    systemctl is-active "$reader" machma-mcp-tunnel.service
    curl --noproxy '*' --retry 8 --retry-connrefused --retry-delay 3 -fsS http://127.0.0.1:8766/readyz
)
```

Der Tunnel wartet beim Start auf die lokalen MCP-Metadaten. Bei einem Fehler oder Prozessende startet systemd nach 15 Sekunden erneut. Nach Änderungen an einer bereits laufenden Unit oder am Schlüssel `sudo systemctl restart machma-mcp-tunnel.service` ausführen. Nach dem nächsten geplanten Neustart die drei letzten Prüfungen ohne manuelle Starthilfe wiederholen und in ChatGPT `inspection_actions` oder `data_catalog` abrufen.

Bleibt der Tunnel unerreichbar, die lokalen Metadaten, den TLS-Proxy, DNS, die Belegung von Port 8766 und `sudo journalctl -b -u machma-mcp-tunnel.service -n 50` prüfen. Keine Token oder Protokolle mit Zugangsdaten weitergeben. Zum Abschalten `sudo systemctl disable --now machma-mcp-tunnel.service` ausführen.

## 3. Die ChatGPT-Verbindung einmalig erneuern

[OpenAI beschreibt die Voraussetzungen für die Erneuerung](https://help.openai.com/de-de/articles/12584461-connecting-custom-mcp-servers-in-chatgpt). In der [Entra-Konfiguration](https://learn.microsoft.com/entra/identity-platform/scopes-oidc#the-offline_access-scope) die Zustimmung für dauerhaften Zugriff und die Anmelderichtlinien des Webclients prüfen. Das vom Dienst verwendete Entra-Profil `https://login.microsoftonline.com/<Mandanten-ID>/oauth21/2026-08/.well-known/openid-configuration` muss `offline_access` in `scopes_supported` anbieten.

In ChatGPT die Werkzeuge und OAuth-Metadaten aktualisieren. Bei einer festen Scope-Liste die freigegebenen Bereiche entsprechend ergänzen.

| Verwendung | Angeforderte Bereiche |
| --- | --- |
| Summen | `<MCP_RESOURCE_URL>/Reports.Read` und `offline_access` |
| Detailabfragen | zusätzlich `<MCP_RESOURCE_URL>/Details.Read` |
| Verkehrssicherung | zusätzlich `<MCP_RESOURCE_URL>/Inspections.Write` |

`offline_access` steht ohne URL-Präfix in der OAuth-Anfrage. Es ist keine zusätzliche Fachberechtigung im Zugriffstoken. ChatGPT verwaltet die Erneuerung. Der MCP-Server speichert keine Refresh-Tokens und prüft bei jedem Aufruf die Gültigkeit und Berechtigungen des Zugriffstokens.

Mit dem berechtigten Konto neu verbinden. Wenn ChatGPT die alte Konfiguration weiterverwendet, die private App mit demselben Tunnel und OAuth-Client neu anlegen und die angezeigte Rücksprungadresse mit der Entra-Registrierung abgleichen. Nach Ablauf des ersten Zugriffstokens eine Leseabfrage wiederholen. Falls erneut eine Anmeldung nötig ist, in den Entra-Anmeldeprotokollen nach abgelehnten nicht interaktiven Anmeldungen, widerrufener Zustimmung oder einer vorgeschriebenen Anmeldehäufigkeit suchen.

Zum Prüfen der [Sammelfreigabe](README.md#mehrere-änderungen-in-einer-karte) acht Kategorien vorschlagen lassen. Alle acht Namen müssen in einer Karte stehen. Mit **Abbrechen** lässt sich das im laufenden Betrieb ohne Änderung prüfen.
