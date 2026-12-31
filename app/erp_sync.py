from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable

from flask import current_app
from sqlalchemy import or_
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from time import monotonic, sleep
from wowipy.exceptions import WowiPyException

from .audit import audit
from .extensions import db
from app.models import (
    Commission,
    CommissionLocalStatus,
    CommissionSyncState,
    ErpOperationType,
    ErpOutboxOperation,
    ErpOutboxState,
    WebhookEvent,
    utc_now,
    CommissionPhoto,
    CommissionAttachment,
    HealthHeartbeat
)
from .wowiport import (
    CommissionStatusConflict,
    ERP_OPERATION_STATUS,
    WowiportService,
    mark_commission_deleted,
    sync_commission_from_erp,
)
from .document_sync import sync_commission_documents
from .push_service import (
    process_push_batch,
    requeue_stale_push_deliveries,
)
from .commission_priority import sync_ticket_commission_priorities
from .workflow_notifications import process_workflow_notification_batch
from .process_info_service import (
    process_process_info_work,
    sync_process_infos,
)
from .ticket_service import fetch_ticket_row, sync_ticket_mirror, upsert_ticket_row

from .external_craftsman_service import (
    process_external_assignment_mail_batch,
)
from .tenant_notifications import process_tenant_notification_batch
from .tenant_sms_notifications import process_tenant_sms_notification_batch
from .completion_notifications import process_completion_notification_batch
from .dms_service import process_dms_batch
from .worker_monitor import worker_step
from .worker_pause import WowiportPause


def _status_target(commission: Commission) -> dict[str, Any]:
    return {
        "erp_id": commission.erp_id,
        "erp_idnum": (commission.erp_idnum or "").strip(),
        "craftsman_erp_id": commission.craftsman_erp_id,
    }


def enqueue_erp_operation(
    commission: Commission,
    operation_type: ErpOperationType,
    idempotency_key: str,
    payload: dict[str, Any] | None = None,
    *,
    actor_user_id: int | None = None,
) -> ErpOutboxOperation:
    with db.session.no_autoflush:
        existing = ErpOutboxOperation.query.filter_by(
            idempotency_key=idempotency_key,
        ).one_or_none()

    if existing is not None:
        return existing

    operation_payload = dict(payload or {})
    if operation_type.value in ERP_OPERATION_STATUS:
        operation_payload["status_target"] = _status_target(commission)

    if (
        actor_user_id is not None
        and operation_type.value in ERP_OPERATION_STATUS
    ):
        raw_payload = dict(commission.raw_payload or {})
        baseline_status = raw_payload.get("push_sync_status")

        if baseline_status is None:
            baseline_status = [
                commission.status_id,
                commission.status_code,
            ]
            raw_payload["push_sync_status"] = baseline_status
            commission.raw_payload = raw_payload

        operation_payload["push_origin"] = {
            "actor_user_id": actor_user_id,
            "baseline_signature": raw_payload.get("sync_signature"),
            "baseline_status": list(baseline_status),
            "consumed": False,
        }

    operation = ErpOutboxOperation(
        commission=commission,
        operation_type=operation_type.value,
        idempotency_key=idempotency_key,
        payload=operation_payload,
        state=ErpOutboxState.PENDING.value,
        available_at=utc_now(),
    )
    if not commission.has_pending_cancellation or operation_type == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE:
        commission.erp_sync_state = CommissionSyncState.PENDING.value
        commission.erp_sync_message = None
    db.session.add(operation)
    return operation


def enqueue_pending_commission_photo_uploads(
    limit: int = 100,
) -> int:
    photos = (
        CommissionPhoto.query
        .join(
            Commission,
            Commission.id
            == CommissionPhoto.commission_id,
        )
        .filter(
            CommissionPhoto.source.in_(
                (
                    "app",
                    "web",
                )
            ),
            CommissionPhoto.context == "order",
            CommissionPhoto.active.is_(True),
            CommissionPhoto.external_document_id.is_not(
                None
            ),
            or_(
                CommissionPhoto.erp_sync_state.is_(None),
                CommissionPhoto.erp_sync_state
                != CommissionSyncState.SYNCED.value,
            ),
            Commission.erp_id.is_not(None),
        )
        .order_by(
            CommissionPhoto.created_at.asc(),
            CommissionPhoto.id.asc(),
        )
        .limit(limit)
        .all()
    )

    for photo in photos:
        enqueue_erp_operation(
            photo.commission,
            ErpOperationType.UPLOAD_COMMISSION_PHOTO,
            (
                "commission-photo:"
                f"{photo.external_document_id}"
            ),
            {
                "photo_id": photo.id,
            },
        )

    if photos:
        db.session.commit()

    return len(photos)


def enqueue_pending_commission_attachment_uploads(limit: int = 100) -> int:
    attachments = CommissionAttachment.query.join(Commission).filter(
        CommissionAttachment.source == "web", CommissionAttachment.active.is_(True),
        CommissionAttachment.erp_sync_state != CommissionSyncState.SYNCED.value,
        Commission.erp_id.is_not(None),
    ).order_by(CommissionAttachment.created_at, CommissionAttachment.id).limit(limit).all()
    for attachment in attachments:
        enqueue_erp_operation(
            attachment.commission, ErpOperationType.UPLOAD_COMMISSION_ATTACHMENT,
            f"commission-attachment:{attachment.external_document_id}", {"attachment_id": attachment.id},
        )
    if attachments:
        db.session.commit()
    return len(attachments)


def process_due_work(
    outbox_limit: int = 20,
    webhook_limit: int = 50,
    push_limit: int = 50,
    *,
    progress: Callable[[], None] | None = None,
) -> dict[str, int]:
    from .mobile_sync import process_mobile_deliveries

    pause = WowiportPause.configured()

    def run_wowiport_step(action, *args):
        if pause.active():
            return 0
        return action(*args, pause=pause)

    steps = (
        ("mobile_deliveries", lambda: process_mobile_deliveries(pause=pause)),
        ("requeue_stale_work", requeue_stale_work),
        ("commission_photo_uploads", enqueue_pending_commission_photo_uploads),
        ("commission_attachment_uploads", enqueue_pending_commission_attachment_uploads),
        ("webhooks", lambda: run_wowiport_step(process_webhook_batch, webhook_limit)),
        ("outbox", lambda: run_wowiport_step(process_outbox_batch, outbox_limit)),
        ("process_infos", lambda: run_wowiport_step(process_process_info_work)),
        ("external_assignment_emails", process_external_assignment_mail_batch),
        ("push", lambda: process_push_batch(push_limit)),
        ("tenant_notifications", lambda: run_wowiport_step(process_tenant_notification_batch)),
        ("tenant_sms_notifications", lambda: run_wowiport_step(process_tenant_sms_notification_batch)),
        ("completion_notifications", process_completion_notification_batch),
        ("workflow_notifications", lambda: process_workflow_notification_batch(pause=pause)),
        ("dms", process_dms_batch),
    )
    result = {}
    for name, action in steps:
        with worker_step(name):
            count = action()
        if name not in {"requeue_stale_work", "commission_photo_uploads", "commission_attachment_uploads"}:
            result[name] = count
        if progress is not None:
            progress()
    return result


def requeue_stale_work() -> None:
    threshold = utc_now() - timedelta(minutes=15)

    ErpOutboxOperation.query.filter(
        ErpOutboxOperation.state == ErpOutboxState.PROCESSING.value,
        ErpOutboxOperation.locked_at < threshold,
    ).update(
        {
            ErpOutboxOperation.state: ErpOutboxState.FAILED.value,
            ErpOutboxOperation.available_at: utc_now(),
            ErpOutboxOperation.locked_at: None,
        },
        synchronize_session=False,
    )

    WebhookEvent.query.filter(
        WebhookEvent.processed.is_(False),
        WebhookEvent.processing_at < threshold,
    ).update(
        {
            WebhookEvent.processing_at: None,
            WebhookEvent.next_attempt_at: utc_now(),
        },
        synchronize_session=False,
    )

    requeue_stale_push_deliveries()

    db.session.commit()


def process_outbox_batch(limit: int, *, pause: WowiportPause | None = None) -> int:
    processed = 0
    service: WowiportService | None = None

    while processed < limit and not (pause and pause.active()):
        operation_id = claim_outbox_operation()

        if operation_id is None:
            break

        status_result = None
        try:
            if service is None:
                service = WowiportService()

            status_result = execute_outbox_operation(operation_id, service)
            finish_outbox_operation(operation_id, status_result, service=service)
        except CommissionStatusConflict as exc:
            current_app.logger.warning(
                "erp_outbox_status_conflict operation_id=%s error=%s", operation_id, exc,
            )
            fail_outbox_operation(operation_id, exc, status_result)
        except Exception as exc:
            current_app.logger.exception(
                "erp_outbox_operation_failed operation_id=%s",
                operation_id,
            )
            fail_outbox_operation(operation_id, exc, status_result)

        processed += 1

    return processed


def _run_outbox_transaction(
    action: Callable[[], int | None], *, stage: str, operation_id: int | None = None,
) -> int | None:
    db.session.rollback()
    for attempt in range(3):
        try:
            return action()
        except OperationalError as exc:
            db.session.rollback()
            error_code = exc.orig.args[0] if exc.orig.args else None
            if error_code not in (1020, 1205, 1213) or attempt == 2:
                raise
            current_app.logger.warning(
                "erp_outbox_transaction_retry stage=%s operation_id=%s error_code=%s attempt=%s",
                stage, operation_id, error_code, attempt + 1,
            )


def claim_outbox_operation() -> int | None:
    return _run_outbox_transaction(_claim_outbox_operation, stage="claim")


def _claim_outbox_operation() -> int | None:
    previous = ErpOutboxOperation.__table__.alias()
    earlier_status_pending = db.select(previous.c.id).where(
        previous.c.commission_id == ErpOutboxOperation.commission_id,
        previous.c.id < ErpOutboxOperation.id,
        (previous.c.state == ErpOutboxState.PROCESSING.value) | (
            (ErpOutboxOperation.operation_type != ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value)
            & previous.c.state.in_((ErpOutboxState.PENDING.value, ErpOutboxState.FAILED.value))
        ),
        previous.c.operation_type.in_(ERP_OPERATION_STATUS),
    ).exists()
    operation = ErpOutboxOperation.query.filter(
        ErpOutboxOperation.state.in_(
            [
                ErpOutboxState.PENDING.value,
                ErpOutboxState.FAILED.value,
            ]
        ),
        ErpOutboxOperation.available_at <= utc_now(),
        (ErpOutboxOperation.state == ErpOutboxState.PENDING.value)
        | ErpOutboxOperation.payload["retry_mode"].as_string().is_distinct_from("manual"),
        ErpOutboxOperation.commission.has(Commission.approval_state != "pending"),
        ~ErpOutboxOperation.operation_type.in_(ERP_OPERATION_STATUS)
        | ~earlier_status_pending,
    ).order_by(
        ErpOutboxOperation.available_at.asc(),
        ErpOutboxOperation.id.asc(),
    ).with_for_update(
        skip_locked=True,
    ).first()

    if operation is None:
        db.session.rollback()
        return None

    operation_id = operation.id
    operation.state = ErpOutboxState.PROCESSING.value
    if operation.payload.get("retry_mode") == "manual":
        payload = dict(operation.payload)
        del payload["retry_mode"]
        operation.payload = payload
    operation.locked_at = utc_now()
    operation.attempt_count += 1
    db.session.commit()
    return operation_id


@dataclass(frozen=True)
class CommissionStatusResult:
    commission_id: int
    attempt_count: int
    target: dict[str, Any]
    previous_status_id: int | None
    reconciled_status_id: int | None


@dataclass(frozen=True)
class CommissionOperationResult:
    commission_id: int
    attempt_count: int
    operation_type: str
    data: dict[str, Any]


def _creation_reference_values(commission: Commission) -> dict[str, Any]:
    return {name: deepcopy(getattr(commission, name)) for name in (
        "company_code_code", "company_code_erp_id", "creditor_erp_id",
        "responsible_official_repair_erp_id", "crafts_process_erp_id",
        "erp_external_identification_number", "sales_tax_code", "sales_tax_erp_id",
        "crafts_process_type_code", "crafts_process_type_erp_id",
        "crafts_process_status_code", "crafts_process_status_erp_id", "raw_payload",
        "building_erp_id", "building_idnum", "apartment_address",
        "license_agreement_id", "use_unit_id", "use_unit_idnum",
    )}


def _send_commission_status(
    operation: ErpOutboxOperation, service: WowiportService,
) -> CommissionStatusResult:
    commission = operation.commission
    require_erp_id(commission)
    target = _status_target(commission)
    if not all(target.values()) or target != operation.payload.get("status_target", target):
        raise CommissionStatusConflict("Die Auftrags- oder Handwerkerzuordnung fehlt oder hat sich geändert.")
    if commission.deleted_at is not None or commission.local_status == CommissionLocalStatus.DELETED.value:
        raise CommissionStatusConflict("Der Auftrag ist lokal gelöscht.")

    kind = operation.operation_type
    missing_reason = kind == ErpOperationType.REFUSE_COMMISSION.value and not (commission.completion_reason or "").strip()
    transitions = {
        ErpOperationType.ACCEPT_COMMISSION.value: ((12,), service.mark_commission_accepted),
        ErpOperationType.REFUSE_COMMISSION.value: ((12,), service.mark_commission_canceled),
        ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value: ((12, 7), service.mark_commission_canceled),
        ErpOperationType.COMPLETE_COMMISSION.value: (
            (11,) if operation.payload.get("invoice_id") else (7,), service.mark_commission_done,
        ),
        ErpOperationType.AWAIT_INVOICE.value: ((7,), service.mark_commission_await_invoice),
    }
    allowed, send = transitions[kind]
    target_id, _ = ERP_OPERATION_STATUS[kind]
    commission_id = commission.id
    attempt_count = operation.attempt_count
    previous_status_id = commission.status_id
    verify_first = (
        attempt_count > 1 or "status_target" not in operation.payload or missing_reason
        or previous_status_id not in allowed
        or kind == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value
    )
    db.session.rollback()

    def confirmed_status() -> int | None:
        current_id = service.read_commission_status(**target)
        if kind == ErpOperationType.ACCEPT_COMMISSION.value and previous_status_id in (9, 11):
            if current_id == previous_status_id:
                return current_id
            raise CommissionStatusConflict("Der gespeicherte Abschluss weicht vom aktuellen Wowiport-Status ab.")
        if current_id == target_id:
            return current_id
        if kind == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value and current_id in (9, 11):
            raise CommissionStatusConflict("Der Auftrag wurde in Wowiport bereits abgeschlossen.")
        if current_id == 12 and allowed == (7,):
            raise RuntimeError("Die Annahme ist in Wowiport noch nicht sichtbar. Der Status wird erneut geprüft.")
        if current_id not in allowed or (previous_status_id in (9, 10, 11) and previous_status_id not in allowed):
            labels = {12: "Warte auf Annahme", 7: "Angenommen", 9: "Erledigt", 10: "Storniert", 11: "Rechnungseingang erwartet"}
            raise CommissionStatusConflict(
                f"Der Status „{labels.get(current_id, current_id)}“ in Wowiport und der lokal gespeicherte "
                f"Stand erlauben keinen Wechsel zu „{labels[target_id]}“."
            )
        return None

    reconciled_status_id = confirmed_status() if verify_first else None
    if reconciled_status_id is None:
        if missing_reason:
            raise CommissionStatusConflict("Für den nicht abgeschlossenen Auftrag fehlt die Begründung.")
        try:
            send(target["erp_id"])
        except WowiPyException:
            reconciled_status_id = confirmed_status()
            if reconciled_status_id is None:
                raise
    return CommissionStatusResult(commission_id, attempt_count, target, previous_status_id, reconciled_status_id)


def execute_outbox_operation(
    operation_id: int,
    service: WowiportService,
) -> CommissionStatusResult | CommissionOperationResult:
    operation = db.session.get(ErpOutboxOperation, operation_id)

    if operation is None:
        raise RuntimeError("ERP-Outbox-Eintrag wurde nicht gefunden.")

    saved_result = operation.payload.get("execution_result")
    if saved_result is not None:
        return CommissionOperationResult(
            saved_result["commission_id"], operation.attempt_count,
            saved_result["operation_type"], deepcopy(saved_result["data"]),
        )

    commission = operation.commission
    if commission.approval_state == "pending":
        raise RuntimeError("Der Auftrag wartet noch auf die Freigabe durch einen anderen Sachbearbeiter.")
    result = CommissionOperationResult(
        commission.id, operation.attempt_count, operation.operation_type,
        {
            "target": _status_target(commission), "previous_local_status": commission.local_status,
            "previous_status_id": commission.status_id,
        },
    )
    if (
        commission.local_status == CommissionLocalStatus.CANCELED.value
        and operation.operation_type != ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value
        and operation.operation_type in (*ERP_OPERATION_STATUS, ErpOperationType.CANCEL_COMMISSION.value)
    ):
        result.data["skipped"] = True
        return result

    if (
            operation.operation_type
            == ErpOperationType.CREATE_COMMISSION.value
    ):
        previous_references = _creation_reference_values(commission)
        service.resolve_commission_reference_ids(commission)
        response = (
            service.create_commission_waiting_for_acceptance(
                commission
            )
        )
        result_data = (
            response.data[0]
            if isinstance(response.data, list) and response.data
            else response.data
        )

        if not isinstance(result_data, dict):
            raise RuntimeError("OPENWOWI hat keine Auftragsdaten zurückgegeben.")

        erp_id = result_data.get("Id", result_data.get("id"))
        erp_idnum = result_data.get("IdNum", result_data.get("idNum"))

        if erp_id is None or not erp_idnum:
            raise RuntimeError(
                "OPENWOWI hat keine vollständige Auftragsnummer zurückgegeben."
            )

        references = _creation_reference_values(commission)
        result.data.update(
            erp_id=int(erp_id), erp_idnum=str(erp_idnum),
            references={name: value for name, value in references.items() if value != previous_references[name]},
            previous_references={name: previous_references[name] for name, value in references.items() if value != previous_references[name]},
        )
        if commission.is_retrospective:
            external = commission.assignment_type == "external"
            awaits_invoice = external or commission.tenant_charge_requested
            result.data.update(
                status_id=11 if awaits_invoice else 9, status_code="AwaitInvoice" if awaits_invoice else "Done",
                local_status=(
                    CommissionLocalStatus.TENANT_CHARGE_REVIEW.value if commission.tenant_charge_requested else
                    CommissionLocalStatus.AWAITING_INVOICE.value if external else CommissionLocalStatus.DONE.value
                ),
            )
        else:
            result.data.update(
                status_id=12, status_code="WaitForCraftsmanFeedback",
                local_status=CommissionLocalStatus.WAITING_FOR_ACCEPTANCE.value,
            )

    elif operation.operation_type in ERP_OPERATION_STATUS:
        return _send_commission_status(operation, service)

    elif operation.operation_type == ErpOperationType.CANCEL_COMMISSION.value:
        return result

    elif (
        operation.operation_type
        == ErpOperationType.UPLOAD_COMMISSION_PHOTO.value
    ):
        require_erp_id(commission)

        try:
            photo_id = int(
                (operation.payload or {}).get(
                    "photo_id"
                )
                or 0
            )
        except (TypeError, ValueError):
            photo_id = 0

        photo = db.session.get(
            CommissionPhoto,
            photo_id,
        )

        if (
            photo is None
            or photo.commission_id
            != commission.id
        ):
            raise RuntimeError(
                "Das zu übertragende Foto wurde nicht gefunden."
            )

        result.data.update(document_id=photo.id, external_document_id=photo.external_document_id)
        if photo.active:
            uploaded_row = (
                service.upload_commission_photo(
                    commission,
                    photo,
                )
            )

            file_guid = (
                uploaded_row.get("FileGuid")
                or uploaded_row.get("fileGuid")
                or uploaded_row.get("file_guid")
            )
            file_id = (
                uploaded_row.get("Id")
                or uploaded_row.get("id")
            )

            external_file_identity = (
                file_guid
                or file_id
            )

            if external_file_identity is None:
                raise RuntimeError(
                    "OPENWOWI hat keine Dokument-ID zurückgegeben."
                )

            result.data["external_id"] = f"Commission:{external_file_identity}"
    elif operation.operation_type == ErpOperationType.UPLOAD_COMMISSION_ATTACHMENT.value:
        require_erp_id(commission)
        attachment = db.session.get(CommissionAttachment, (operation.payload or {}).get("attachment_id"))
        if attachment is None or attachment.commission_id != commission.id:
            raise RuntimeError("Die zu übertragende Datei wurde nicht gefunden.")
        result.data.update(document_id=attachment.id, external_document_id=attachment.external_document_id)
        if attachment.active:
            uploaded_row = service.upload_commission_attachment(commission, attachment)
            file_guid = uploaded_row.get("FileGuid") or uploaded_row.get("fileGuid") or uploaded_row.get("file_guid")
            file_id = uploaded_row.get("Id") or uploaded_row.get("id")
            if not file_guid and file_id is None:
                raise RuntimeError("OPENWOWI hat keine Dokument-ID zurückgegeben.")
            result.data.update(external_file_guid=file_guid, external_id=str(file_id or file_guid))
    else:
        raise RuntimeError(
            f"Unbekannte ERP-Operation: {operation.operation_type}"
        )

    return result


def _save_outbox_result(operation_id: int, result: CommissionOperationResult) -> None:
    operation = db.session.get(ErpOutboxOperation, operation_id, with_for_update=True, populate_existing=True)
    if (
        operation is None or operation.state != ErpOutboxState.PROCESSING.value
        or operation.attempt_count != result.attempt_count
    ):
        db.session.rollback()
        return
    operation.payload = {**operation.payload, "execution_result": {
        "commission_id": result.commission_id, "operation_type": result.operation_type,
        "data": deepcopy(result.data),
    }}
    db.session.commit()


def _merge_creation_payload(previous: Any, current: Any, expected: Any) -> Any:
    if current == previous or current == expected:
        return deepcopy(expected)
    if not all(value is None or isinstance(value, dict) for value in (previous, current, expected)):
        raise CommissionStatusConflict("Die Auftragsdaten haben sich während der Übertragung geändert.")
    previous, current, expected = previous or {}, current or {}, expected or {}
    merged = deepcopy(current)
    missing = object()
    for key in previous.keys() | expected.keys():
        previous_value = previous.get(key, missing)
        expected_value = expected.get(key, missing)
        if expected_value == previous_value:
            continue
        current_value = current.get(key, missing)
        if current_value != previous_value and current_value != expected_value:
            raise CommissionStatusConflict("Die Auftragsdaten haben sich während der Übertragung geändert.")
        if expected_value is missing:
            merged.pop(key, None)
        else:
            merged[key] = deepcopy(expected_value)
    return merged


def _apply_outbox_result(
    commission: Commission, operation: ErpOutboxOperation, result: CommissionOperationResult,
    service: WowiportService | None,
) -> None:
    data = result.data
    if result.operation_type != operation.operation_type:
        raise CommissionStatusConflict("Die ERP-Aktion wurde während der Übertragung geändert.")
    if data.get("skipped"):
        return
    if (
        commission.deleted_at is not None or commission.local_status == CommissionLocalStatus.DELETED.value
        or commission.approval_state == "pending"
    ):
        raise CommissionStatusConflict("Der Auftrag wurde während der Übertragung gelöscht oder wartet auf Freigabe.")
    target = data["target"]
    current_target = _status_target(commission)
    created_target = {**target, "erp_id": data.get("erp_id"), "erp_idnum": data.get("erp_idnum")}
    if current_target != target and not (
        operation.operation_type == ErpOperationType.CREATE_COMMISSION.value and current_target == created_target
    ):
        raise CommissionStatusConflict("Die Auftrags- oder Handwerkerzuordnung hat sich während der Übertragung geändert.")

    previous_local_status = commission.local_status
    if operation.operation_type == ErpOperationType.CREATE_COMMISSION.value:
        erp_id = data["erp_id"]
        conflicting_commission_id = db.session.execute(
            db.select(Commission.id).where(Commission.erp_id == erp_id, Commission.id != commission.id)
        ).scalar_one_or_none()
        if conflicting_commission_id is not None:
            raise CommissionStatusConflict(
                f"Wowiport-ID {erp_id} für Auftrag {commission.id} ist bereits dem lokalen Auftrag "
                f"{conflicting_commission_id} zugeordnet. Bitte ERP-Ziel und die Spiegelungsstände "
                "von Backend und Wowiport prüfen. Die bestehende Zuordnung wurde nicht verändert."
            )
        for name, value in data["references"].items():
            current_value = getattr(commission, name)
            if name == "raw_payload":
                value = _merge_creation_payload(data["previous_references"][name], current_value, value)
            elif current_value != data["previous_references"][name] and current_value != value:
                raise CommissionStatusConflict("Die Auftragsdaten haben sich während der Übertragung geändert.")
            setattr(commission, name, deepcopy(value))
        commission.erp_id = erp_id
        commission.erp_idnum = data["erp_idnum"]
        if commission.status_id in (None, data["previous_status_id"], data["status_id"]):
            commission.status_id = data["status_id"]
            commission.status_code = data["status_code"]
            if commission.local_status == data["previous_local_status"]:
                commission.local_status = data["local_status"]
        db.session.flush()
        try:
            document_result = sync_commission_documents(
                commission=commission, service=service or WowiportService(), force=True,
            )
            current_app.logger.info(
                "commission_document_sync_completed commission_id=%s erp_id=%s result=%s",
                commission.id, commission.erp_id, document_result,
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            commission.document_sync_failed_at = utc_now()
            commission.document_sync_error = str(exc)[:4000]
            current_app.logger.exception(
                "commission_document_sync_failed commission_id=%s erp_id=%s", commission.id, commission.erp_id,
            )
    elif operation.operation_type == ErpOperationType.CANCEL_COMMISSION.value:
        if commission.completion_successful is False:
            commission.local_status = CommissionLocalStatus.COMPLETION_REVIEW.value
            commission.completed_at = None
    else:
        is_photo = operation.operation_type == ErpOperationType.UPLOAD_COMMISSION_PHOTO.value
        document = db.session.get(
            CommissionPhoto if is_photo else CommissionAttachment, data["document_id"],
            with_for_update=True, populate_existing=True,
        )
        if (
            document is None or document.commission_id != commission.id
            or document.external_document_id != data["external_document_id"]
        ):
            raise CommissionStatusConflict("Die zugehörige Datei hat sich während der Übertragung geändert.")
        if "external_id" in data:
            document.external_id = data["external_id"]
            if is_photo:
                document.external_entity_name = "Commission"
                document.external_entity_id = commission.erp_id
            else:
                document.external_file_guid = data["external_file_guid"]
                document.source_entity_name = "Commission"
                document.source_entity_id = commission.erp_id
            document.external_updated_at = utc_now()
        document.erp_sync_state = CommissionSyncState.SYNCED.value
        document.erp_sync_message = None
        document.erp_synced_at = utc_now()
    commission.synced_at = utc_now()
    if commission.local_status != previous_local_status:
        commission.status_changed_at = commission.synced_at


def _apply_commission_status(
    commission: Commission, operation: ErpOutboxOperation, result: CommissionStatusResult,
) -> None:
    if (
        commission.deleted_at is not None or commission.local_status == CommissionLocalStatus.DELETED.value
        or commission.approval_state == "pending" or _status_target(commission) != result.target
    ):
        raise CommissionStatusConflict("Die Auftragszuordnung oder Freigabe hat sich während der Übertragung geändert.")

    status_id, status_code = ERP_OPERATION_STATUS[operation.operation_type]
    if result.reconciled_status_id is not None and result.reconciled_status_id != status_id:
        if commission.status_id != result.reconciled_status_id:
            raise CommissionStatusConflict("Der Abschluss hat sich während des Statusabgleichs geändert.")
        return
    if commission.status_id not in (result.previous_status_id, status_id):
        raise CommissionStatusConflict("Der Wowiport-Status hat sich während der Übertragung erneut geändert.")
    commission.status_id = status_id
    commission.status_code = status_code
    commission.synced_at = utc_now()
    previous_local_status = commission.local_status
    if (
        operation.operation_type == ErpOperationType.ACCEPT_COMMISSION.value
        and previous_local_status in {CommissionLocalStatus.WAITING_FOR_ACCEPTANCE.value, CommissionLocalStatus.OPEN.value}
        and commission.rejected_at is None and commission.review_resolved_at is None
    ):
        commission.local_status = CommissionLocalStatus.IN_PROGRESS.value
    elif (
        operation.operation_type == ErpOperationType.COMPLETE_COMMISSION.value
        and operation.payload.get("invoice_id")
        and previous_local_status == CommissionLocalStatus.TENANT_CHARGE_REVIEW.value
    ):
        commission.local_status = CommissionLocalStatus.DONE.value
    if commission.local_status != previous_local_status:
        commission.status_changed_at = commission.synced_at


def finish_outbox_operation(
    operation_id: int, status_result: CommissionStatusResult | CommissionOperationResult | None,
    *, service: WowiportService | None = None,
) -> None:
    if isinstance(status_result, CommissionOperationResult):
        _run_outbox_transaction(
            lambda: _save_outbox_result(operation_id, status_result),
            stage="save_result", operation_id=operation_id,
        )
    _run_outbox_transaction(
        lambda: _finish_outbox_operation(operation_id, status_result, service=service),
        stage="finish", operation_id=operation_id,
    )


def _finish_outbox_operation(
    operation_id: int, status_result: CommissionStatusResult | CommissionOperationResult | None,
    *, service: WowiportService | None = None,
) -> None:
    if status_result is not None:
        commission = db.session.get(Commission, status_result.commission_id, with_for_update=True, populate_existing=True)
        operation = db.session.get(ErpOutboxOperation, operation_id, with_for_update=True, populate_existing=True)
        if (
            operation is None or operation.state != ErpOutboxState.PROCESSING.value
            or operation.attempt_count != status_result.attempt_count
        ):
            db.session.rollback()
            return
        if commission is None or operation.commission_id != commission.id:
            raise CommissionStatusConflict("Der zugehörige lokale Auftrag wurde nicht gefunden.")
        if isinstance(status_result, CommissionOperationResult):
            _apply_outbox_result(commission, operation, status_result, service)
        else:
            _apply_commission_status(commission, operation, status_result)
    else:
        operation = db.session.get(ErpOutboxOperation, operation_id)
        if operation is None:
            return
        commission = operation.commission

    operation.state = ErpOutboxState.SUCCEEDED.value
    operation.completed_at = utc_now()
    operation.locked_at = None
    operation.last_error = None
    db.session.flush()
    if status_result is None:
        db.session.refresh(commission, with_for_update=True)
    if not commission.has_pending_cancellation or operation.operation_type == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value:
        remaining_query = ErpOutboxOperation.query.filter(
            ErpOutboxOperation.commission_id == commission.id,
            ErpOutboxOperation.id != operation.id,
            ErpOutboxOperation.operation_type.in_(ERP_OPERATION_STATUS),
            ErpOutboxOperation.state.in_((ErpOutboxState.PENDING.value, ErpOutboxState.PROCESSING.value, ErpOutboxState.FAILED.value)),
        )
        if commission.local_status == CommissionLocalStatus.CANCELED.value and commission.status_id == 10:
            remaining_query = remaining_query.filter(ErpOutboxOperation.operation_type == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value)
        remaining = remaining_query.order_by((ErpOutboxOperation.state == ErpOutboxState.FAILED.value).desc(), ErpOutboxOperation.id).with_for_update().first()
        commission.erp_sync_state = (
            CommissionSyncState.SYNCED.value if remaining is None else
            CommissionSyncState.FAILED.value if remaining.state == ErpOutboxState.FAILED.value else
            CommissionSyncState.PENDING.value
        )
        commission.erp_sync_message = remaining.last_error if remaining is not None and remaining.state == ErpOutboxState.FAILED.value else None

    audit(
        "erp.outbox.succeeded",
        "commission",
        operation.commission_id,
        {
            "operation_type": operation.operation_type,
            "operation_id": operation.id,
            **({"reconciled_status_id": status_result.reconciled_status_id} if isinstance(status_result, CommissionStatusResult) and status_result.reconciled_status_id else {}),
        },
    )

    db.session.commit()


def fail_outbox_operation(
    operation_id: int,
    error: Exception,
    result: CommissionStatusResult | CommissionOperationResult | None = None,
) -> None:
    _run_outbox_transaction(
        lambda: _fail_outbox_operation(operation_id, error, result),
        stage="fail", operation_id=operation_id,
    )


def _fail_outbox_operation(
    operation_id: int,
    error: Exception,
    result: CommissionStatusResult | CommissionOperationResult | None,
) -> None:
    operation = db.session.get(ErpOutboxOperation, operation_id, with_for_update=True, populate_existing=True)

    if operation is None or operation.state == ErpOutboxState.SUCCEEDED.value:
        db.session.rollback()
        return

    if result is not None and operation.attempt_count != result.attempt_count:
        db.session.rollback()
        return
    if isinstance(result, CommissionOperationResult):
        operation.payload = {**operation.payload, "execution_result": {
            "commission_id": result.commission_id, "operation_type": result.operation_type,
            "data": deepcopy(result.data),
        }}

    delay_seconds = min(
        30 * (2 ** min(max(operation.attempt_count - 1, 0), 7)),
        3600,
    )
    message = str(error)[:4000]
    if isinstance(error, CommissionStatusConflict):
        operation.payload = {**operation.payload, "retry_mode": "manual"}
        message = f"Bitte die Zuordnung und den Status in Wowiport prüfen. {message}"
    if (
        operation.operation_type
        == ErpOperationType.UPLOAD_COMMISSION_PHOTO.value
    ):
        try:
            photo_id = int(
                (operation.payload or {}).get(
                    "photo_id"
                )
                or 0
            )
        except (TypeError, ValueError):
            photo_id = 0

        photo = db.session.get(
            CommissionPhoto,
            photo_id,
        )

        if (
            photo is not None
            and photo.commission_id
            == operation.commission_id
        ):
            photo.erp_sync_state = (
                CommissionSyncState.FAILED.value
            )
            photo.erp_sync_message = message

    if operation.operation_type == ErpOperationType.UPLOAD_COMMISSION_ATTACHMENT.value:
        attachment = db.session.get(CommissionAttachment, (operation.payload or {}).get("attachment_id"))
        if attachment is not None and attachment.commission_id == operation.commission_id:
            attachment.erp_sync_state = CommissionSyncState.FAILED.value
            attachment.erp_sync_message = message

    operation.state = ErpOutboxState.FAILED.value
    operation.available_at = utc_now() + timedelta(seconds=delay_seconds)
    operation.locked_at = None
    operation.last_error = message
    commission = operation.commission
    if not commission.has_pending_cancellation or operation.operation_type == ErpOperationType.CANCEL_COMMISSION_FROM_OFFICE.value:
        commission.erp_sync_state = CommissionSyncState.FAILED.value
        commission.erp_sync_message = message

    audit(
        "erp.outbox.failed",
        "commission",
        operation.commission_id,
        {
            "operation_type": (
                operation.operation_type
            ),
            "operation_id": operation.id,
            "attempt_count": (
                operation.attempt_count
            ),
            "next_attempt_seconds": None if operation.payload.get("retry_mode") == "manual" else delay_seconds,
            "error": message,
        },
    )

    db.session.commit()


def process_webhook_batch(limit: int, *, pause: WowiportPause | None = None) -> int:
    processed = 0

    while processed < limit and not (pause and pause.active()):
        event_id = claim_webhook_event()

        if event_id is None:
            break

        try:
            process_webhook_event(event_id)
            finish_webhook_event(event_id)
        except Exception as exc:
            current_app.logger.exception(
                "wowiport_webhook_processing_failed event_id=%s",
                event_id,
            )
            fail_webhook_event(event_id, exc)

        processed += 1

    return processed


def claim_webhook_event() -> int | None:
    db.session.rollback()

    for attempt in range(3):
        try:
            return _claim_webhook_event()
        except OperationalError as exc:
            db.session.rollback()
            error_code = exc.orig.args[0] if exc.orig.args else None
            if error_code not in (1020, 1205, 1213) or attempt == 2:
                raise
            current_app.logger.warning(
                "webhook_claim_retry error_code=%s attempt=%s",
                error_code, attempt + 1,
            )


def _claim_webhook_event() -> int | None:
    event = WebhookEvent.query.filter(
        WebhookEvent.processed.is_(False),
        WebhookEvent.processing_at.is_(None),
        or_(
            WebhookEvent.next_attempt_at.is_(None),
            WebhookEvent.next_attempt_at <= utc_now(),
        ),
    ).order_by(
        WebhookEvent.received_at.asc(),
        WebhookEvent.id.asc(),
    ).with_for_update(
        skip_locked=True,
    ).first()

    if event is None:
        db.session.rollback()
        return None

    event_id = event.id
    event.processing_at = utc_now()
    event.attempt_count += 1
    db.session.commit()
    return event_id


def process_webhook_event(event_id: int) -> None:
    event = db.session.get(WebhookEvent, event_id)

    if event is None:
        raise RuntimeError("Webhook-Ereignis wurde nicht gefunden.")

    if (event.entity_type or "").casefold() == "ticket":
        if event.entity_id is None:
            raise RuntimeError(
                "Webhook enthält keine Ticket-ID."
            )

        ticket_erp_id = event.entity_id
        action = event.action
        deleted = (action or "").casefold() == "deleted"
        service = WowiportService()
        ticket_row = (
            None if deleted else fetch_ticket_row(ticket_erp_id, service)
        )

        db.session.rollback()
        if deleted:
            sync_ticket_mirror(ticket_erp_id, service, deleted=True)
        else:
            upsert_ticket_row(ticket_row)
        db.session.commit()

        count = sync_ticket_commission_priorities(
            ticket_erp_id,
            service,
            deleted=deleted,
        )

        event.message = (
            "Ticket gespiegelt; Priorität für "
            f"{count} Aufträge geprüft"
        )

        audit(
            "webhook.wowiport",
            "ticket",
            ticket_erp_id,
            {
                "action": action,
                "event_id": event_id,
            },
        )
        return

    entity_type = "".join(
        character
        for character
        in (
                event.entity_type
                or ""
        ).casefold()
        if character.isalnum()
    )

    if entity_type in {
        "craftprocess",
        "craftsprocess",
    }:
        if event.entity_id is None:
            raise RuntimeError(
                "Webhook enthält keine "
                "Vorgangs-ID."
            )

        if (
                event.action
                or ""
        ).casefold() != "deleted":
            sync_process_infos(
                event.entity_id,
                notify=True,
            )

        event.message = (
            "Vorgangsinformationen verarbeitet"
        )

        audit(
            "webhook.wowiport",
            "crafts_process",
            event.entity_id,
            {
                "action": event.action,
                "event_id": event.id,
            },
        )
        return

    if (event.entity_type or "").casefold() != "commission":
        event.message = "Ignorierte Entität"
        return

    if event.entity_id is None:
        raise RuntimeError("Webhook enthält keine Auftrags-ID.")

    if (event.action or "").casefold() == "deleted":
        commission = mark_commission_deleted(event.entity_id)
    else:
        commission = sync_commission_from_erp(event.entity_id)

    event.message = (
        "Verarbeitet"
        if commission is not None
        else "Nicht relevant"
    )

    audit(
        "webhook.wowiport",
        "commission",
        event.entity_id,
        {
            "action": event.action,
            "event_id": event.id,
        },
    )


def finish_webhook_event(event_id: int) -> None:
    event = db.session.get(WebhookEvent, event_id)

    if event is None:
        return

    event.processed = True
    event.processed_at = utc_now()
    event.processing_at = None
    event.next_attempt_at = None
    db.session.commit()


def fail_webhook_event(
    event_id: int,
    error: Exception,
) -> None:
    db.session.rollback()
    event = db.session.get(WebhookEvent, event_id)

    if event is None:
        return

    delay_seconds = min(
        30 * (2 ** min(max(event.attempt_count - 1, 0), 7)),
        3600,
    )

    event.processing_at = None
    event.next_attempt_at = utc_now() + timedelta(seconds=delay_seconds)
    event.message = str(error)[:4000]
    db.session.commit()


def require_erp_id(commission: Commission) -> None:
    if commission.erp_id is None:
        raise RuntimeError("Der Auftrag besitzt noch keine OPENWOWI-ID.")


def run_worker(
    poll_seconds: int,
) -> None:
    last_heartbeat = None

    def update_heartbeat():
        nonlocal last_heartbeat
        current_time = monotonic()

        if (
            last_heartbeat is None
            or current_time - last_heartbeat >= 60
        ):
            with worker_step("heartbeat"):
                heartbeat = db.session.get(
                    HealthHeartbeat,
                    "worker",
                )

                if heartbeat is None:
                    heartbeat = HealthHeartbeat(
                        name="worker",
                        last_seen_at=utc_now(),
                    )
                    db.session.add(heartbeat)
                else:
                    heartbeat.last_seen_at = utc_now()

                db.session.commit()
                last_heartbeat = monotonic()

    while True:
        try:
            update_heartbeat()
            result = process_due_work(progress=update_heartbeat)
        except Exception:
            current_app.logger.exception("worker_iteration_failed")
            result = {}
        finally:
            db.session.remove()

        if not any(result.values()):
            sleep(max(poll_seconds, 1))


