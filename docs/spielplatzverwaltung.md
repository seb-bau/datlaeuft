# Spielplätze und zusammengesetzte Prüfungen

Die Verwaltung befindet sich unter Verkehrssicherung → Spielplätze. Sie verwendet lokale Stammdaten und übernimmt keine Spielplätze, Geräte, Prüfinhalte, Benutzerzuordnungen oder Zeitpläne aus einer bestehenden Datenbank.

## Einrichtung

1. Vollständige Detailpläne bleiben für die bisherigen Prüfgruppen verfügbar. Neue wiederverwendbare Prüfinhalte werden in der Detailplanverwaltung als Prüfbaustein angelegt und veröffentlicht.
2. Gerätetypen erhalten je aktivierter Prüfart einen oder mehrere veröffentlichte Bausteine. Mehrere Bausteine ermöglichen beispielsweise die Zusammensetzung eines Kombigeräts.
3. Ein Spielplatz wird einer aktiven Wirtschaftseinheit und optional einem zugehörigen Gebäude zugeordnet. Mehrere Spielplätze am selben Gebäude sind möglich.
4. Jedes reale Gerät erhält eine eigene Kennung. Gleiche Gerätetypen können beliebig oft vorkommen. Herstellerunterlagen und Standortfotos können über Dokumentverweise zugeordnet werden.
5. Für die kurze regelmäßige Prüfung und die jährliche Hauptinspektion werden eigene Prüfpläne mit Platzbaustein, Zeitplan und Zuständigkeit eingerichtet. Ein kurzer Prüfplan kann die Sicht- und Funktionskontrolle über seine Bausteine zusammenfassen. Sichtkontrolle und operative Inspektion können bei Bedarf auch getrennt geplant werden. Prüfbausteine, Gerätetypen und Zeitpläne werden vollständig in der Verwaltung gepflegt. Es werden keine unternehmensbezogenen Bestände, Prüfkataloge oder Standardintervalle mitgeliefert.

Ein Platz ohne prüfpflichtige Geräte erhält weiterhin die allgemeinen Prüfpunkte. Fehlt für ein prüfpflichtiges Gerät ein veröffentlichter Baustein der benötigten Prüfart, wird ein Erzeugungsfehler angezeigt. Das Gerät wird nicht stillschweigend ausgelassen.

Eigene Prüfplanhinweise werden neutral dargestellt. Die Datenmigration `df93c6b0a251` entfernt einmalig die importierten Textblöcke „INTERVALL PRÜFEN: Bestandsangabe …“ mit dem zugehörigen Konformitätshinweis sowie „Erste Prüfung ab Startdatum; frühere Prüfdaten unbekannt …“ aus Spielplatz-Prüfplänen. Andere Notizen und normale Prüfgruppen bleiben erhalten. Die ursprünglichen und bereinigten Texte werden im Änderungsprotokoll gespeichert. Zeitpläne, Prüffristen und bestehende Prüfaufträge werden durch diese Bereinigung nicht geändert. Ein Downgrade stellt nur seit der Bereinigung unveränderte Hinweise wieder her.

## Prüfpläne gesammelt anlegen

Unter **Verkehrssicherung → Spielplätze → Prüfpläne gesammelt anlegen** können Verwaltungsberechtigte die fehlenden Pläne für alle aktiven Spielplätze oder eine Auswahl ergänzen.

1. Spielplätze auswählen und eine oder mehrere Prüfarten aktivieren.
2. Je Prüfart einen veröffentlichten Platzbaustein, den Zeitplan und den Beginn der ersten Prüfperiode angeben. Ein zurückliegendes Datum kann mehrere sofort zu erzeugende Prüfaufträge auslösen.
3. Einen festen Prüfer oder eine Abteilung mit optionaler Vertretung auswählen. Prüffrist, automatische Archivierung und die drei zusammengehörigen Angaben für Mängelaufträge lassen sich je Prüfart einstellen.
4. **Vorschau erstellen** zeigt je Spielplatz und Prüfart den Plannamen, den ermittelten Prüfer, die Zahl sofort entstehender Aufträge und mögliche Hindernisse. Bei einem zukünftigen Start ohne fällige Aufträge wird der Gerätebestand zum geplanten Start geprüft.
5. Mit **Prüfpläne verbindlich anlegen** nur die mit **Anlegen** gekennzeichneten Pläne speichern. Die Zahl im Schaltflächentext zeigt den Umfang der Freigabe.

Bereits vorhandene Pläne bleiben auch dann erhalten, wenn sie deaktiviert sind. Für blockierte Pläne zuerst die angezeigten Ursachen beheben, etwa fehlende Zuordnungen unter **Gerätetypen und Prüfbausteine**. Anschließend kann die Sammelanlage für dieselbe Auswahl erneut aufgerufen werden. Ein Platzbaustein ersetzt keine Gerätezuordnung.

Die Webvorschau gilt 30 Minuten für das angemeldete Konto. Beim Bestätigen werden die Angaben und der Prüfumfang erneut geprüft. Bei Abweichungen ist eine neue Vorschau erforderlich. Tritt beim Speichern oder bei der Auftragserzeugung ein Fehler auf, wird der gesamte Speichervorgang zurückgerollt. Für jeden angelegten Plan gibt es einen Eintrag im Änderungsprotokoll.

Die [Sammelanlage über MachMa!](../machma_mcp/README.md#spielplatzpläne-gesammelt-anlegen) verwendet dieselben Regeln. Eine zusätzliche Datenbankmigration ist nicht erforderlich.

## Prüfarten und gemeinsame Vorlagen

Unter **Verkehrssicherung → Spielplätze → Gemeinsame Vorlagen** lassen sich die Anzeigenamen der drei Prüfarten ändern. Die Schlüssel bleiben erhalten. Die bisherige operative Inspektion dient als Verschleißprüfung und kann mit eigenem Prüfplan, Zeitplan, Platzbaustein und Prüfer geführt werden.

| Schlüssel | Vorgabe für die Anzeige |
| --- | --- |
| `visual` | Sichtprüfung |
| `operational` | Verschleißprüfung |
| `annual` | Jahresprüfung |

1. Den Baustein für den gesamten Platz einmal in der Detailplanverwaltung veröffentlichen und bei den betreffenden Spielplatzplänen auswählen. Er erscheint einmal pro Auftrag, auch auf einem Platz ohne Geräte.
2. Gerätespezifische Bausteine wie bisher je Gerätetyp und Prüfart zuordnen. Eine gemeinsame Vorlage allein ersetzt diese Zuordnung nicht.
3. Einen weiteren Prüfbaustein mit den gemeinsam verwendeten Prüfpunkten veröffentlichen. Unter **Gemeinsame Vorlagen** den Baustein, die Prüfart und die Position am Anfang oder Ende auswählen.
4. Eine positive Zahl für die Reihenfolge eintragen. An jeder Position gilt die aufsteigende Reihenfolge. Bei Gleichstand entscheidet die ID der Zuordnung.
5. Einzelne Gerätetypen auswählen oder die Vorlage für alle jetzigen und künftigen Gerätetypen aktivieren. Eine Vorlage lässt sich für mehrere Prüfarten getrennt konfigurieren.

Ist derselbe Baustein zusätzlich direkt einem Gerätetyp zugeordnet, erscheint er bei diesem Gerät nur einmal an der gewählten Vorlagenposition. Eine Veröffentlichung oder geänderte Zuordnung aktualisiert die betroffenen unbearbeiteten Spielplatzprüfungen. Der Baustein selbst bleibt beim Entfernen einer Zuordnung erhalten. Für einen bewussten Austausch offener Aufträge steht die vorhandene Neuerstellung mit Vorschau zur Verfügung.

WattNu zeigt die Vorlagen am jeweiligen Gerät eingeklappt mit der Zahl offener Punkte an. **Alle nicht vorhanden** berücksichtigt nur zulässige offene Punkte dieser Vorlage am ausgewählten Gerät. Die App fragt nur dann nach einer gemeinsamen Begründung, wenn mindestens einer dieser Punkte sie verlangt. Sie ergänzt den Text nur an den betreffenden Punkten und erhält vorhandene Notizen. Die [Planvorgabe für „Nicht vorhanden“](inspection-categories-and-bulk-editing.md) wird je Prüfbaustein eingestellt. Bereits bewertete oder ausgenommene Punkte bleiben unverändert. Fehlt ein Pflichtfoto, bleibt der Punkt offen. Die App speichert die Änderungen gemeinsam lokal und synchronisiert sie mit der jeweiligen Ergebnisversion. Prüfungen ohne Spielplatzzuordnung und alte Aufträge ohne Vorlagendaten behalten die gewohnten Abschnitte.

### Pflege über die Flask-Shell

Die Migration legt keine Gerätetypen, Vorlagen, Prüfpunkte oder Zuordnungen an. Bei einer Einrichtung über die Flask-Shell stehen in `app.models` folgende Felder zur Verfügung.

| Modell | Verwendung |
| --- | --- |
| `SafetyInspectionGroup` | `playground_id`, `inspection_kind` und `template_id` für den einmaligen Platzbaustein |
| `SafetyInspectionTemplate` | `allow_not_present=True` und `require_not_present_note=False` erlauben die Bewertung ohne Begründung. |
| `SafetyInspectionTemplateItem` | `allow_not_present=None` übernimmt beide Vorgaben des Bausteins. Bei `True` gilt die eigene Einstellung `require_not_present_note`, bei `False` ist die Bewertung gesperrt. |
| `PlaygroundEquipmentProfile` | `equipment_type_id`, `inspection_kind` und `template_id` für die gerätespezifischen Bausteine |
| `PlaygroundInspectionBlock` | Je Prüfart und Baustein eine Zeile mit `inspection_kind`, `template_id`, `placement` (`before` oder `after`) und `position_index` ab 1 |
| `PlaygroundInspectionBlock.all_types` | Bei `True` alle Gerätetypen einbeziehen. Bei `False` der Beziehung `equipment_types` die gewünschten `PlaygroundEquipmentType`-Objekte zuweisen. |
| `PlaygroundInspectionLabel` | Optional einen eigenen Anzeigenamen als `label` je `inspection_kind` setzen |

Die verwendeten Vorlagen müssen aktive, veröffentlichte Prüfbausteine mit `usage="component"` sein. Bei manuellen Änderungen an einer bestehenden Zuordnung die `revision` erhöhen, damit ein bereits geöffnetes Formular die Änderung erkennt.

## Prüfarten für einen ganzen Gerätetyp festlegen

Unter **Verkehrssicherung → Spielplätze → Gerätetypen und Prüfbausteine** den Typ auswählen. Unter **Erforderliche Prüfungen für diesen Gerätetyp** die gewünschten Prüfarten auswählen und speichern. Ohne Haken entfällt der gesamte Typ bei allen drei Prüfarten. Der Gerätetyp kann dabei aktiv bleiben.

Die Einstellung gilt sofort für bestehende und neue Geräte auf allen Spielplätzen. Eine Prüfung ist nur erforderlich, wenn die Prüfart am Typ und am Gerät aktiviert ist. Die Bausteine und die individuellen Einstellungen bleiben gespeichert. Wer die Prüfart am Typ wieder aktiviert, übernimmt damit auch die bisherigen Ausnahmen einzelner Geräte. Der Platzbaustein bleibt erhalten.

Die Migration `ab41d63e092c` aktiviert zunächst alle Prüfarten am Typ. Die bisherigen Geräteeinstellungen bleiben damit wirksam. In MachMa! unterstützen `type_create` und `type_edit` dieselben drei Schalter wie einzelne Geräte. In der Geräteabfrage zeigen `effective_visual_inspection`, `effective_operational_inspection` und `effective_annual_inspection` die kombinierte Vorgabe an.

## Gerätebestand und Freigabe

Unter **Spielgeräte → Bearbeiten** oder **Gerät hinzufügen** legen Sie für jedes Gerät die **erforderlichen Prüfungen** fest. Bei neuen Geräten sind Sichtprüfung, Verschleißprüfung und Jahresprüfung vorausgewählt. Entfernen Sie den Haken bei jeder Prüfart, für die das Gerät entfallen soll. Dokumentieren Sie den Grund im Feld für die Bestandsänderung.

Das Gerät bleibt im Bestand sichtbar. Bei abgewählten Prüfarten entfällt es vollständig, auch bei gemeinsamen Vorlagen und der Sammelanlage. Ein fehlender Baustein blockiert nur eine ausgewählte Prüfart. Ohne Haken entfällt das Gerät bei allen drei Prüfarten. Die Platzkontrolle bleibt erhalten.

Die Änderung gilt für neue und noch unbearbeitete Aufträge der geänderten Prüfart. Begonnene, mobil vorbereitete und abgeschlossene Prüfungen behalten ihren Umfang. Beim erneuten Setzen eines Hakens gelten wieder die normalen Regeln für Geräte und Bausteine.

In MachMa! unterstützen `equipment_create` und `equipment_edit` die Felder `requires_visual_inspection`, `requires_operational_inspection` und `requires_annual_inspection`. Mit `true` ist die Prüfung erforderlich, mit `false` entfällt sie. Beim Bearbeiten bleiben nicht angegebene Einstellungen erhalten. Die Migration `df7c91e24a63` übernimmt eine bisherige Ausnahme für alle drei Prüfarten. Alle übrigen Geräte behalten alle drei Prüfarten.

Für den Wechsel zu **In Betrieb** wählen Sie den Status und speichern. Einbaudatum, Freigabedatum, Abnahmenachweis und Änderungsgrund sind dafür optional. Beim Anlegen eines Geräts mit diesem Status genügen Gerätekennung, Bezeichnung und Gerätetyp. In MachMa! reicht für den Wechsel bei einem vorhandenen Gerät das Feld `status` mit dem Wert `active`. Ohne eigenen Änderungsgrund protokolliert MachMa! den Statuswechsel.

Die ausgewählten Regelprüfungen berücksichtigen ein Gerät ohne Datumsangaben sofort. Ist ein Freigabedatum angegeben, gilt es ab diesem Tag. Ohne Freigabedatum wird ein eingetragenes Einbaudatum berücksichtigt. Leere Felder bleiben leer. Der Status allein dokumentiert keine Abnahme.

Geplante oder noch nicht freigegebene Geräte gehören nicht zu regulären Prüfungen. Geräte mit dem Status „Bestandsgerät – Abnahmenachweis offen“ gehören ab dem Datum der Bestandserfassung zum Prüfumfang. Die Bestandserfassung bestätigt weder einen früheren Einbau noch eine Abnahme oder Freigabe. Gesperrte Geräte bleiben in Regelprüfungen sichtbar. Ein Abbaudatum wirkt ab dem angegebenen Tag. Die Historie mit den bisherigen Nachweisen bleibt erhalten.

## Geänderte Prüfvorgaben

Die Anwendung gleicht offene Spielplatzprüfungen beim Veröffentlichen eines Bausteins, beim Wechsel des Platzbausteins und bei Änderungen an Gerätezuordnungen und gemeinsamen Vorlagen ab. Dazu gehören die Reihenfolge der Vorlagen und geänderte Standardvorgaben für „Nicht vorhanden“. Entwürfe der Prüfpunkte werden erst bei der Veröffentlichung übernommen. Dieselben Regeln gelten bei Änderungen über MachMa!.

- **Unbearbeitet** – Die Prüfung erhält die aktuellen Punkte und bei Änderungen eine neue Umfangsversion. Auftragsnummer, Fristen, Prüfer und unveränderte Prüfpunkte bleiben erhalten. Ergänzungsaufträge behalten ihre eigene Geräteauswahl.
- **Begonnen oder mobil vorbereitet** – Die bisherigen Prüfpunkte und Bewertungen bleiben verbindlich. Ein Hinweis erscheint in der Webansicht und nach der Synchronisation in einer WattNu-Version mit Unterstützung für das optionale Feld `playground.requirements_notice`. Allein durch neue Prüfvorgaben entsteht kein Ergänzungsauftrag.
- **Abgeschlossen, abgelaufen oder abgebrochen** – Die Prüfung bleibt unverändert.
- **Fehlende Zuordnung** – Wenn der neue Umfang nicht vollständig ermittelt werden kann, bleibt die bisherige Prüfung erhalten. Der Hinweis nennt den Grund. Bei der Korrektur der Zuordnung erfolgt ein neuer Abgleich.

Der Abgleich erfolgt beim Speichern der betreffenden Änderung. Bereits vor dem Update veröffentlichte Änderungen lösen keinen rückwirkenden Massenlauf aus. Es ist keine Datenbankmigration nötig.

Für gemeinsame Vorlagen gilt eine Ausnahme bei der Begründungspflicht. Wird „Zulassen ohne Begründung“ gewählt, entfällt die bisherige Begründungspflicht auch bei vorbereiteten und begonnenen Aufträgen für bereits zulässige Prüfpunkte mit Planvorgabe. Bei früher geänderten Vorlagen genügt es, die offene Prüfung in WattNu mit Internetverbindung erneut zu öffnen. Die Korrektur wird protokolliert. Der Prüfumfang, die Versionsnummern, Einzelregeln, Ausschlüsse, Fotopflichten und gespeicherten Angaben bleiben erhalten. Eine spätere Verschärfung betrifft bereits vorbereitete Aufträge nicht.

## Bestehende Prüfaufträge

- Beim Wechsel von „Bestandsgerät – Abnahmenachweis offen“ zu „In Betrieb“ bleiben bereits berücksichtigte Prüfpunkte erhalten. Allein der Statuswechsel löst keine Ergänzungsprüfung aus. Kommt ein Gerät erstmals zum Prüfumfang hinzu oder ändert sich gleichzeitig etwa sein Standort, gleicht MachMa! den Auftrag wie bei anderen Bestandsänderungen ab.
- Wurden frühere Ergänzungen zu einer abgeschlossenen Prüfung wegen einer reinen Aktivierung abgebrochen, fasst der nächste Prüflauf sie nicht erneut zusammen. Dafür müssen die gespeicherten Gerätedaten und Prüfbausteine bis auf Status und Versionsnummer übereinstimmen. Das gilt nur für dieselbe Geräteversion und denselben Hauptauftrag. Bereits offene Ergänzungen bleiben bestehen.
- Bei unbearbeiteten, noch nicht mobil vorbereiteten Prüfungen entfernt die Anwendung die Prüfpunkte abgebauter oder ausgetauschter Geräte einschließlich der zugehörigen gemeinsamen Vorlagen. Für das neue Gerät erscheinen die aktuell erforderlichen Punkte. Die allgemeinen Platzprüfungen und die Ergebnis-IDs unveränderter Geräte bleiben erhalten. Auch bei einer offenen Ergänzung gilt dies für deren Geräteauswahl.
- WattNu zeigt nach dem Aktualisieren nur die verbleibenden und neuen Punkte an. Entfallene Punkte zählen nicht zum Prüffortschritt. Das Änderungsprotokoll hält fest, welche Punkte entfallen sind. Bei älteren unbearbeiteten Aufträgen entfernt der nächste Prüflauf frühere automatische Ausschlüsse wegen Bestandsänderungen. Öffnet der Prüfer den Auftrag vorher in WattNu, erfolgt die Bereinigung direkt vor der mobilen Vorbereitung.
- Nach Bearbeitungsbeginn oder mobiler Vorbereitung bleibt der Umfang bestehen. Neue oder sicherheitsrelevant geänderte Geräte erhalten einen verknüpften Ergänzungsauftrag einschließlich Platzbaustein für die betroffene Umgebung.
- Abgeschlossene Prüfungen und PDF-Dateien werden durch Bestandsänderungen nicht verändert. Ergänzungen sind gesonderte Aufträge mit eigenen Ergebnissen und Protokollen.
- Eine offene Ergänzung wird in der Spielplatzübersicht und in WattNu sichtbar. Der ursprüngliche Abschluss bestätigt ausschließlich den damals dokumentierten Prüfumfang.
- Die mobile Vorbereitung reserviert den Umfang auch dann, wenn noch keine Ergebnisse eingegeben wurden. Damit bleibt der Umfang bei Offline-Arbeit stabil. Der Abschluss übermittelt die bearbeitete Umfangsversion; eine abweichende Version führt zu einem Konflikt, ohne gespeicherte Ergebnisse zu löschen.

Bausteinversionen und Geräteangaben werden im Auftrag festgehalten. Änderungen an Bausteinen gelten für neu erzeugte Umfänge. Für eine vollständige Neuzusammenstellung bereits offener Aufträge steht die nachfolgend beschriebene Neuerstellung zur Verfügung. Die allgemeine Löschfunktion für unbearbeitete Altaufträge lässt Spielplatzaufträge unverändert.

Die Liste der Prüfaufträge und die Spielplatzansicht zeigen unter **Erstellt am**, wann das System den Auftrag angelegt hat. In den Auftragsdetails steht dieser Zeitpunkt unter **Vom System erstellt am**. Alle Zeitangaben zum Auftrag erscheinen in Berliner Ortszeit.

## Prüfungen endgültig löschen

Nur Administratoren können Prüfaufträge einschließlich abgeschlossener Prüfungen dauerhaft löschen. Bei einer fehlerhaften Prüfung stehen zwei Wege zur Verfügung.

- In den **Details des Prüfauftrags** löscht „Prüfungen dieses Plans für diese Periode löschen“ den Hauptauftrag und alle zugehörigen Ergänzungs- und Ersatzaufträge desselben Prüfplans und Zeitraums.
- In der **Spielplatzansicht** erfasst „Alle Prüfungen dieses Spielplatzes löschen“ sämtliche Pläne und Zeiträume. Die Vorschau enthält auch ältere Prüfungen außerhalb der letzten 100 angezeigten Aufträge.

Prüfe die Liste in der Vorschau, gib den Grund an und bestätige die Löschung. Die Vorschau gilt 30 Minuten. Bei zwischenzeitlichen Änderungen ist eine neue Bestätigung erforderlich. Während einer laufenden Protokollübertragung musst du deren Abschluss abwarten.

Die Löschung entfernt Ergebnisse, Mängel, Fotos, lokale Protokolle, Archivierungsaufträge und zugehörige Prüfzeitbuchungen. Bereits erteilte Reparaturaufträge und extern archivierte Dokumente bleiben bestehen. Die Änderungshistorie hält fest, wer die Löschung aus welchem Grund vorgenommen hat. Noch ausstehende mobile Eingaben lassen sich danach nicht mehr in die gelöschten Aufträge übernehmen.

Spielplatz, Geräte und Prüfpläne bleiben erhalten. Mit **Fällige Prüfungen aktualisieren** oder beim nächsten automatischen Prüflauf entstehen für aktive Pläne wieder unbearbeitete Aufträge nach den geltenden Vorgaben. Das gilt auch für bereits fällige frühere Zeiträume. Die ursprünglichen Fristen der Prüfpläne gelten weiter.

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

Vor dem Backend-Start werden die Alembic-Migrationen mit `flask --app wsgi:app db upgrade` bis einschließlich `ce3127f48b06` eingespielt. Für die mobile Bearbeitung von Spielplatzaufträgen ist die zugehörige WattNu-Version erforderlich. Bisherige Prüfaufträge bleiben kompatibel. Der Bestandsimport bleibt ein gesonderter Schritt.

## Fehlende GPS-Koordinaten gesammelt ermitteln

Die Spielplatzübersicht bietet für Verwaltungsberechtigte „Fehlende GPS-Koordinaten ermitteln“, solange mindestens einem Spielplatz eine Koordinate fehlt. Sind bei allen Spielplätzen beide Koordinaten hinterlegt oder noch keine Spielplätze erfasst, wird die Schaltfläche ausgeblendet. Die Sammelseite enthält aktive und deaktivierte Spielplätze, bei denen mindestens eine Koordinate fehlt. Vorhandene oder teilweise ausgefüllte Koordinaten werden beibehalten; unvollständige Einträge können anschließend manuell vervollständigt werden. Die Sammelseite zeigt den Bearbeitungsstatus ohne Koordinatenwerte.

Ist ein Gebäude derselben Wirtschaftseinheit zugeordnet und fehlt die eigene Adresse oder entspricht sie der Gebäudeadresse, werden vorhandene gültige Gebäudekoordinaten übernommen. Sonst wird die eigene Adresse über die vorhandene Geoapify-Konfiguration abgefragt. Ohne eigene Adresse kann die Adresse des zugeordneten Gebäudes verwendet werden. Die externe Abfrage wird nur bei aktiviertem Geocoding und hinterlegtem API-Schlüssel ausgeführt. Der konfigurierte Mindestabstand zwischen Anfragen wird auch in der Sammelverarbeitung berücksichtigt.

Automatisch gespeichert werden nur gültige Koordinaten eines Gebäude- oder Ortstreffers (`building` oder `amenity`) mit einem Geoapify-Vertrauenswert von mindestens 0,9. Straßen-, Ortsmittelpunkte und unsichere Treffer bleiben zur manuellen Prüfung offen. Adress- und Gebäudepositionen sind Näherungen und bestätigen nicht die exakte Lage eines Spielplatzes. Die Koordinaten werden ausschließlich in der Stammdatenbearbeitung angezeigt und können dort korrigiert werden. Die Spielplatz-Detailansicht enthält keinen GPS-Bereich.

Die Seite muss während der Verarbeitung geöffnet bleiben. Es wird nacheinander gearbeitet und jedes Ergebnis einzeln gespeichert. „Anhalten“ lässt die laufende Ermittlung noch abschließen. Nach einer Unterbrechung kann die Verarbeitung fortgesetzt oder für die verbleibenden fehlenden Koordinaten erneut gestartet werden. Ein Verbindungsfehler oder eine Störung des Geocoding-Dienstes hält weitere Abrufe an; bereits gespeicherte Ergebnisse bleiben erhalten.

Vor dem Speichern werden die Stammdaten erneut geprüft. Zwischenzeitliche manuelle Änderungen werden nicht überschrieben. Ältere Bearbeitungsformulare erkennen zwischenzeitlich geänderte GPS-Werte und verlangen ein Neuladen. Quelle, verwendete Adresse, Koordinaten, Benutzer und betroffene Prüfaufträge werden protokolliert. Fehlende GPS-Daten offener Prüfungen werden ebenfalls ergänzt, wenn deren gespeicherte Wirtschaftseinheit, Gebäudezuordnung und Adresse noch zum Spielplatz passen. Abgeschlossene und abgebrochene Prüfungen bleiben unverändert. Prüfumfang, Bewertungen, Fotos und Umfangsversionen werden nicht verändert. Reine GPS-Korrekturen ändern keine Inventar- oder Standortrevision und erzeugen damit keine Ergänzungsprüfungen. Manuelle GPS-Korrekturen aktualisieren passende offene Prüfungen ebenfalls, sofern deren Position noch der bisherigen Spielplatzposition entspricht oder fehlt.

Für die Sammelaktion ist keine weitere Datenbankmigration und kein App-Update erforderlich. WattNu übernimmt ergänzte Koordinaten beim nächsten Aktualisieren der Prüfungen.

## Aktuelle Geräteposition aus WattNu übernehmen

Die iOS-App kann die aktuelle Geräteposition nach einer ausdrücklichen Rückfrage als Spielplatzstandort speichern. Der Endpunkt `PATCH /api/safety-inspections/<job_id>/playground-coordinates` nimmt `latitude`, `longitude` und den `coordinate_token` aus den aktuellen Spielplatzdaten des Prüfauftrags entgegen. Listen, Detailabrufe und Offline-Details liefern denselben Token. Das Backend muss vor dem App-Update bereitgestellt werden; eine Datenbankmigration ist nicht nötig.

Nur zur Bearbeitung des Prüfauftrags berechtigte Benutzer können über eine offene Prüfung eines aktiven Spielplatzes speichern. Die Koordinaten werden am Spielplatz sowie an passenden offenen Prüfungen geändert. Historische oder abweichende Prüfungsstandorte bleiben erhalten. Prüfungsinhalte, Umfangsversionen und Inventarrevisionen bleiben erhalten. Das Änderungsprotokoll nennt Benutzer, alte und neue Koordinaten, Quelle „ios“ und betroffene Prüfungen. Ein veralteter oder ungültiger Token wird mit HTTP 409 abgewiesen, damit zwischenzeitliche Korrekturen erhalten bleiben.

