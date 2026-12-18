import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

import pymysql

logger = logging.getLogger("datlaeuft.reports")
CACHE_SECONDS = 30


@dataclass(frozen=True)
class Report:
    title: str
    description: str
    columns: dict[str, str]


REPORTS = {
    "commission_overview": Report(
        "Auftragsbestand",
        "Zählt alle nicht gelöschten Aufträge je Status. Offen bezeichnet nur den "
        "Status „offen“. Das Alter bezieht sich auf das Erfassungsdatum in UTC.",
        {
            "total": "Aufträge insgesamt",
            "recorded_count": "Erfasst",
            "awaiting_approval": "Warten auf Freigabe",
            "awaiting_acceptance": "Warten auf Annahme",
            "open_count": "Offen",
            "in_progress": "In Bearbeitung",
            "completion_review": "Abschlussprüfung",
            "tenant_charge_review": "Prüfung der Mieterbelastung",
            "done_count": "Erledigt",
            "awaiting_invoice": "Warten auf Rechnung",
            "canceled_count": "Storniert",
            "urgent_open": "Offen mit hoher Priorität",
            "older_open": "Offen und vor mehr als 30 Tagen erfasst",
            "undated_open": "Offen ohne Erfassungsdatum",
        },
    ),
    "sync_overview": Report(
        "Synchronisation der Aufträge",
        "Zählt nicht gelöschte Aufträge nach ERP-Status und Fehlern bei Dokumenten "
        "und Medien. Ein Auftrag kann mehrere Fehler haben und zählt insgesamt nur einmal.",
        {
            "erp_pending": "ERP ausstehend",
            "erp_synced": "ERP synchronisiert",
            "erp_failed": "ERP fehlgeschlagen",
            "document_errors": "Aufträge mit Dokumentfehler",
            "media_errors": "Aufträge mit Medienfehler",
            "affected": "Aufträge mit mindestens einem Synchronisationsfehler",
        },
    ),
    "erp_queue": Report(
        "ERP-Warteschlange",
        "Zählt ausstehende, laufende und fehlgeschlagene Übertragungsvorgänge. "
        "Zu einem Auftrag können mehrere Vorgänge gehören. Alter seit Erstellung in UTC.",
        {
            "pending_count": "Ausstehend",
            "processing_count": "In Verarbeitung",
            "failed_count": "Fehlgeschlagen",
            "older_count": "Davon vor mehr als 24 Stunden erstellt",
        },
    ),
}


class Reports:
    def __init__(self, socket: str):
        self.socket = socket
        self.lock = threading.Lock()
        self.cache = {}

    def read(self, name: str) -> dict[str, int]:
        report = REPORTS[name]
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Eine Auswertung läuft bereits. Bitte erneut versuchen.")
        try:
            cached = self.cache.get(name)
            if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
                logger.info("Bericht %s aus dem Zwischenspeicher", name)
                return cached[1]
            result = self._query(name, report)
            self.cache[name] = (time.monotonic(), result)
            logger.info("Bericht %s abgerufen", name)
            return result
        except (pymysql.MySQLError, OSError, TypeError, ValueError, OverflowError):
            logger.error("Abruf von %s fehlgeschlagen", name)
            raise RuntimeError("Die Auswertung ist derzeit nicht verfügbar.") from None
        finally:
            self.lock.release()

    def _query(self, name: str, report: Report) -> dict[str, int]:
        with self.transaction() as cursor:
            return fetch_report(cursor, name, report)

    @contextmanager
    def transaction(self):
        with (
            pymysql.connect(
                unix_socket=self.socket,
                user="datlaeuft_mcp",
                database="datlaeuft_mcp",
                connect_timeout=2,
                read_timeout=7,
                write_timeout=2,
                autocommit=True,
                cursorclass=pymysql.cursors.DictCursor,
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute("START TRANSACTION READ ONLY")
            try:
                yield cursor
            finally:
                connection.rollback()


def fetch_report(cursor, name, report):
    cursor.execute(f"SELECT {', '.join(report.columns)} FROM {name} LIMIT 2")
    rows = cursor.fetchall()
    if len(rows) != 1 or rows[0].keys() != report.columns.keys():
        raise ValueError
    row = rows[0]
    if any(type(value) is not int or value < 0 for value in row.values()):
        raise ValueError
    return {label: row[key] for key, label in report.columns.items()}
