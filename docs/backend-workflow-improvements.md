# Auftragskopien, Weiterbelastungen und persönliche Filter

Vor der Bereitstellung `flask db upgrade` ausführen. Die Migration `e06ab8c2d435` folgt auf `df59a7b1c324` und ergänzt persönliche Listeneinstellungen sowie optionale Protokolllogos an den Buchwerken. Bestehende Datensätze bleiben erhalten.

## Aufträge duplizieren

In den Auftragsdetails ersetzt „Auftrag duplizieren“ die bisherige manuelle Synchronisierungsschaltfläche. Die Funktion öffnet die bekannte Auftragserfassung mit den Daten des Originals. Positionen und Planung werden als Vorlage übernommen; aktive Fotos und Dateien werden beim Speichern kopiert. Die Angaben können vor dem Speichern angepasst werden. Das Duplikat erhält eine eigene Identität und durchläuft die normale Freigabe und Übertragung. Die Vorgangs-ID des Originals wird nicht übernommen. Die Herkunft wird protokolliert. Mehrere Kopien sind möglich; die Auftragsprüfung des Originals wird dadurch nicht abgeschlossen.

## Weiterbelastungen an Firmen

Unter „Weiterbelastung erfassen“ steht neben „Mieter“ die Auswahl „Firma / freier Empfänger“ bereit. Hier werden Empfänger, Postanschrift, optional eine E-Mail-Adresse und das ausstellende Buchwerk angegeben. Ein Mietvertrag und ein neuer Wowiport-Stammdatensatz sind dafür nicht erforderlich. Die Anschrift kann im Entwurf korrigiert werden.

Fremdrechnung, Teilbetrag und Anlass werden wie gewohnt erfasst. Nach der Freigabe wird ein Anschreiben vorbereitet. Es enthält den tatsächlichen Belastungsbetrag und die Fremdrechnungsnummer; die Original-PDF wird beigefügt. Die Überweisungsdaten stammen aus dem ausstellenden Buchwerk und werden bei der Freigabe festgeschrieben. Es wird keine zusätzliche Ausgangsrechnungsnummer vergeben. Das Anschreiben wird über den vorhandenen Abschluss- und Versandweg verarbeitet.

## KI-Vorschläge und Zuweisungsregeln

„KI-Vorschläge für dieses Ticket neu berechnen“ setzt ausschließlich den KI-Stand des ausgewählten Tickets zurück. Manuelle Anforderungen werden in der Warteschlange vor automatischen Analysen bearbeitet. Bereits vorgemerkte Hintergrundanalysen anderer Tickets laufen unabhängig gemäß den Einstellungen weiter.

Eine ausdrücklich in einer KI-Regel ausgewählte interne Person folgt derselben Zuweisungslogik wie eine manuelle Auftragsvergabe. Eine fehlende automatische Gewerkezuordnung verhindert das Speichern oder Bearbeiten dieser ausdrücklichen Zuweisung nicht. Der ausgewählte Handwerker muss weiterhin aktiv und für Aufträge verfügbar sein.

## Logos auf Prüfprotokollen

Am Buchwerk kann ein optionales Logo hochgeladen, ersetzt oder entfernt werden. Erlaubt sind PNG, JPEG und WebP bis 1 MB und 16 Megapixel; die Speicherung erfolgt als verkleinertes PNG. Neue Protokollversionen zeigen das Logo des am Prüfauftrag hinterlegten Buchwerks oben rechts. Bereits gespeicherte PDFs werden durch eine spätere Logoänderung nicht verändert.

## Persönliche Filter

Ticketfilter einschließlich Mehrfachauswahl der Sachbearbeiter und Suchtext werden pro Benutzer in der Datenbank gespeichert. Beim Öffnen der Übersicht werden sie auch nach einer erneuten Anmeldung oder auf einem anderen Gerät wiederhergestellt. Explizite Filterlinks bestimmen die angezeigte Auswahl; „Filter zurücksetzen“ stellt die Standardwerte her.

Dasselbe gilt für Sachbearbeiter-, Zuständigkeits- und Statusfilter bei Rechnungen und Weiterbelastungen. Zusätzlich bleiben die Suchfelder, Spaltenfilter, Sortierung und Seiteneinstellungen dieser Tabelle erhalten. Eine verspätete Speicherung einer alten Tabellenansicht kann zurückgesetzte Filter nicht wiederherstellen.
