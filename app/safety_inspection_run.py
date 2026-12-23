from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from threading import Lock

from sqlalchemy import text

from .extensions import db
from .safety_inspection_archive import process_pending_safety_inspection_archives
from .safety_inspection_service import (
    generate_safety_inspection_jobs,
    reconcile_safety_inspection_assignments,
    reconcile_safety_inspection_defects,
)


DEFAULT_ARCHIVE_LIMIT = 50
_local_lock = Lock()


class InspectionRunBusy(RuntimeError):
    pass


class InspectionRunArchiveError(RuntimeError):
    def __init__(self, result: dict[str, dict[str, int]]):
        super().__init__("Die Archivierung wurde abgebrochen.")
        self.result = result


@contextmanager
def _exclusive_run():
    dialect = db.engine.dialect.name
    if dialect in {"mysql", "mariadb"}:
        with db.engine.connect() as connection:
            name = {"name": f"datlaeuft.inspections.{db.engine.url.database}"[:64]}
            acquired = connection.scalar(text("SELECT GET_LOCK(:name, 0)"), name)
            if acquired is None:
                raise RuntimeError("Die Sperre für den Prüflauf konnte nicht gesetzt werden.")
            if acquired != 1:
                raise InspectionRunBusy()
            try:
                yield
            finally:
                connection.scalar(text("SELECT RELEASE_LOCK(:name)"), name)
    elif dialect == "postgresql":
        with db.engine.begin() as connection:
            if not connection.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext('datlaeuft.inspections'))")):
                raise InspectionRunBusy()
            yield
    else:
        if not _local_lock.acquire(blocking=False):
            raise InspectionRunBusy()
        try:
            yield
        finally:
            _local_lock.release()


def execute_safety_inspection_run(
    run_date: date | None = None,
    group_id: int | None = None,
    archive_limit: int = DEFAULT_ARCHIVE_LIMIT,
) -> dict[str, dict[str, int]]:
    with _exclusive_run():
        try:
            connection = db.session.connection()
            if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
                connection.exec_driver_sql("BEGIN")

            result = {
                "generation": generate_safety_inspection_jobs(run_date=run_date, group_id=group_id),
                "assignments": reconcile_safety_inspection_assignments(),
                "defects": reconcile_safety_inspection_defects(),
            }
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

        try:
            result["archive"] = process_pending_safety_inspection_archives(limit=max(archive_limit, 0))
        except Exception as exc:
            db.session.rollback()
            raise InspectionRunArchiveError(result) from exc
        return result
