# Spielplätze und zusammengesetzte Prüfungen

Die Verwaltung befindet sich unter Verkehrssicherung → Spielplätze. Sie verwendet lokale Stammdaten und übernimmt keine Spielplätze, Geräte, Prüfinhalte, Benutzerzuordnungen oder Zeitpläne aus einer bestehenden Datenbank.

## Einrichtung

1. Vollständige Detailpläne bleiben für die bisherigen Prüfgruppen verfügbar. Neue wiederverwendbare Prüfinhalte werden in der Detailplanverwaltung als Prüfbaustein angelegt und veröffentlicht.
2. Gerätetypen erhalten je Prüfart einen oder mehrere veröffentlichte Bausteine. Mehrere Bausteine ermöglichen beispielsweise die Zusammensetzung eines Kombigeräts.
3. Ein Spielplatz wird einer aktiven Wirtschaftseinheit und optional einem zugehörigen Gebäude zugeordnet. Mehrere Spielplätze am selben Gebäude sind möglich.
4. Jedes reale Gerät erhält eine eigene Kennung. Gleiche Gerätetypen können beliebig oft vorkommen. Herstellerunterlagen und Standortfotos können über Dokumentverweise zugeordnet werden.
5. Für die kurze regelmäßige Prüfung und die jährliche Hauptinspektion werden eigene Prüfpläne mit Platzbaustein, Zeitplan und Zuständigkeit eingerichtet. Ein kurzer Prüfplan kann die Sicht- und Funktionskontrolle über seine Bausteine zusammenfassen. Sichtkontrolle und operative Inspektion können bei Bedarf auch getrennt geplant werden. Prüfbausteine, Gerätetypen und Zeitpläne werden vollständig in der Verwaltung gepflegt. Es werden keine unternehmensbezogenen Bestände, Prüfkataloge oder Standardintervalle mitgeliefert.

Ein Platz ohne Geräte erhält weiterhin die allgemeinen Prüfpunkte. Fehlt für ein vorhandenes Gerät ein veröffentlichter Baustein der benötigten Prüfart, wird ein Erzeugungsfehler angezeigt. Das Gerät wird nicht stillschweigend ausgelassen.

## Gerätebestand und Freigabe

Geplante oder noch nicht freigegebene Geräte gehören nicht zu regulären Prüfungen. Die Freigabe erfordert Einbaudatum, Freigabedatum und einen Verweis auf die dokumentierte Abnahme. Dieser Verweis dokumentiert eine außerhalb des Regelprüfauftrags erfolgte Abnahme; er ersetzt keine fachliche Prüfung. Gesperrte Geräte bleiben in Regelprüfungen sichtbar. Ein Abbaudatum wirkt ab dem angegebenen Tag. Es werden keine Geräte mit Nachweisen gelöscht.

Bereits vorhandene Geräte ohne übernommene Abnahmeunterlagen können ausdrücklich als „Bestandsgerät – Abnahmenachweis offen“ erfasst werden. Sie gehören ab dem Datum der Bestandserfassung zum Prüfumfang. Die Bestandserfassung bestätigt weder einen früheren Einbau noch eine Abnahme oder Freigabe. Der Wechsel zu „In Betrieb“ erfordert weiterhin die tatsächlichen Freigabeangaben. Auch ein gesperrtes oder inzwischen abgebautes Bestandsgerät bleibt zeitlich nachvollziehbar.

## Bestehende Prüfaufträge

- Unbearbeitete und noch nicht für die mobile Arbeit vorbereitete Aufträge können ergänzt werden. Vorhandene Ergebnis-IDs bleiben bestehen. Entfallene Punkte bleiben begründet ausgenommen erhalten.
- Nach Bearbeitungsbeginn oder mobiler Vorbereitung bleibt der Umfang bestehen. Neue oder sicherheitsrelevant geänderte Geräte erhalten einen verknüpften Ergänzungsauftrag einschließlich Platzbaustein für die betroffene Umgebung.
- Abgeschlossene Prüfungen und PDF-Dateien werden durch Bestandsänderungen nicht verändert. Ergänzungen sind gesonderte Aufträge mit eigenen Ergebnissen und Protokollen.
- Eine offene Ergänzung wird in der Spielplatzübersicht und in WattNu sichtbar. Der ursprüngliche Abschluss bestätigt ausschließlich den damals dokumentierten Prüfumfang.
- Die mobile Vorbereitung reserviert den Umfang auch dann, wenn noch keine Ergebnisse eingegeben wurden. Damit bleibt der Umfang bei Offline-Arbeit stabil. Der Abschluss übermittelt die bearbeitete Umfangsversion; eine abweichende Version führt zu einem Konflikt, ohne gespeicherte Ergebnisse zu löschen.

Bausteinversionen und Geräteangaben werden im Auftrag festgehalten. Änderungen an Bausteinen gelten für neu erzeugte Umfänge. Für eine vollständige Neuzusammenstellung bereits offener Aufträge steht die nachfolgend beschriebene Neuerstellung zur Verfügung. Die allgemeine Löschfunktion für unbearbeitete Altaufträge lässt Spielplatzaufträge unverändert.

## Offene Prüfungen neu erstellen

Die Spielplatzübersicht bietet für Verwaltungsberechtigte „Alle offenen Prüfungen neu erstellen“. Auf einem einzelnen Spielplatz steht dieselbe Aktion für dessen offene Aufträge zur Verfügung. Die Vorschau zeigt betroffene Prüfungen, den aktuellen Prüfumfang sowie begonnene und mobil vorbereitete Aufträge. Ein Grund und die ausdrückliche Bestätigung sind erforderlich.

Alle noch offenen Aufträge derselben Prüfperiode werden nachvollziehbar abgebrochen und durch einen vollständigen aktuellen Auftrag ersetzt. Neue Prüfungen verwenden die neuesten veröffentlichten Platz- und Gerätebausteine, den aktuellen Gerätebestand und die aktuelle Zuständigkeit. Vorhandene Befunde, Fotos, Mängel und Reparaturaufträge bleiben am bisherigen Auftrag erhalten. Der neue Auftrag beginnt ohne Bewertungen. Prüfperioden und Fristen werden nicht nach hinten verschoben. Offene Ergänzungen zu einer abgeschlossenen Prüfung erhalten eine neue Ergänzung; die abgeschlossene Prüfung und ihre Dokumente bleiben unverändert.

Deaktivierte Plätze und Prüfpläne werden in der Vorschau ausdrücklich als Abbruch ohne Ersatz ausgewiesen. Abgeschlossene, bereits abgebrochene und abgelaufene Aufträge werden nicht ersetzt. Andere Prüfentitäten sind von dieser Funktion nicht betroffen.

Die Vorschau wird bei zwischenzeitlichen Änderungen an Ergebnissen oder Prüfvorgaben ungültig und muss erneut geprüft werden. Der gesamte bestätigte Vorgang wird in einer Transaktion gespeichert; ein Fehler lässt die bisherigen Aufträge unverändert. Wiederholte Übermittlung derselben Bestätigung erzeugt keine weiteren Aufträge. Die regelmäßige Erzeugung folgt der Ersatzverknüpfung, damit keine zweite reguläre Prüfung entsteht. Bisheriger und neuer Auftrag sind im Web und in WattNu miteinander verknüpft.

Auch mobil vorbereitete oder begonnene Aufträge werden ersetzt. Noch nicht synchronisierte mobile Eingaben können danach nicht mehr in den alten Auftrag übernommen werden. Bereits auf dem Server gespeicherte Daten bleiben im bisherigen Auftrag erhalten. Ein alter mobiler Abschluss kann die neue Prüfung nicht abschließen.

## Reparaturen und Archivierung

Prüfmängel verwenden die vorhandene Reparaturauftragsfunktion. Vorgaben für Auftragsart, Gewerk und Leistungsposition werden im Spielplatz-Prüfplan gepflegt. Ohne Gebäudezuordnung wird die Wirtschaftseinheit als ERP-Ziel verwendet. Spielplatz und Gerät bleiben zusätzlich lokal am Auftrag verknüpft.

Für Spielplatzprotokolle existiert eine eigene DMS-Dokumentart. Deren Erstvorgaben übernehmen die vorhandenen allgemeinen Einstellungen für Wirtschaftseinheiten; sie können in der DMS-Verwaltung geändert werden. Ergänzungen erzeugen keine zweite pauschale Zeitbuchung des ursprünglichen Platzbausteins.

## Einführung

Vor dem Backend-Start werden die Alembic-Migrationen bis ce48f6a0b213 eingespielt. Für die mobile Bearbeitung von Spielplatzaufträgen ist die zugehörige WattNu-Version erforderlich. Bisherige Prüfaufträge bleiben kompatibel. Der Bestandsimport bleibt ein gesonderter Schritt.
