# Kartenpunkte und mobile Prioritätsabsenkung

Vor der neuen WattNu-App die Migration mit dem bestehenden Deployment-Ablauf (`flask db upgrade`) ausführen. Die Migration `df59a7b1c324` erstellt die Tabelle `map_point`; sie folgt auf `ce48f6a0b213`.

Administratoren finden unter Verwaltung → System → Kartenpunkte die Verwaltung eigener Kartenstandorte. Pro Punkt werden Bezeichnung, Beschreibung, Breiten- und Längengrad, Sichtbarkeit sowie optional ein Logo gespeichert. Koordinaten mit Dezimalkomma sind erlaubt. PNG-, JPEG- und WebP-Uploads sind auf 1 MB und 16 Megapixel begrenzt und werden als PNG mit höchstens 256 × 256 Pixeln gespeichert. Löschen und Ausblenden entfernen den Punkt beim nächsten Kartenabgleich aus der App. Die Koordinaten bestimmen den Standort; es gibt keine automatische Adresssuche und keine Live-Abfrage zur Belegung von Ladestationen.

`GET /api/map-points` liefert angemeldeten aktiven Benutzern aktive Punkte mit `id`, `title`, `description`, `latitude`, `longitude` und optionalem `logo_path`. Logos sind ebenfalls geschützt. Ihr Inhalts-Hash ist Bestandteil der URL, damit ein geändertes Logo auch mit Offline-Zwischenspeicher ersetzt wird. Die Liste ist für mobile Offline-Snapshots freigegeben. Änderungen der Kartenstammdaten werden protokolliert.

`POST /api/commissions/{id}/priority` akzeptiert ausschließlich `{"priority":"normal"}`. Es gelten die vorhandenen Sicht- und Bearbeitungsrechte. Die Änderung nutzt die bestehende manuelle Prioritätsverwaltung und bleibt deshalb bei Wowiport-Abgleichen erhalten. Ein tatsächlicher Wechsel erzeugt `commission.priority.mobile` mit vorheriger und neuer Priorität, Benutzer und Serverzeitpunkt im Audit-Log und Auftragsverlauf. Ein wiederholter Aufruf erzeugt keinen weiteren Eintrag. Der Endpunkt unterstützt transaktionale Offline-Operationen mit Vergleichsstand und idempotenter Empfangsbestätigung. Vergleichsstände älterer App-Versionen bleiben kompatibel.

Das passende App-Update befindet sich in `seb-bau/WattNu`. Für die Bereitstellung sind Backend und Migration zuerst erforderlich; ein bereits vorhandener App-Stand funktioniert weiter.
