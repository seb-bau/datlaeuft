from .audit import audit
from .extensions import db
from .models import WorkflowNotification
from .settings import SettingKeys, settings, validate_debug_email_address


def archived_charge_documents(invoice, documents):
    entries = {}
    for document in documents:
        identity = str(document.dms_document_id or "").strip()
        if identity and identity.lower() != "unknown" and (document.status == "archived" or document.archived_at is not None):
            entry = {"id": identity, "hostname": document.hostname or "", "repository": document.repository_id or ""}
            entries[(entry["hostname"], entry["repository"], identity)] = entry
    for identity, archived in (
        (invoice.dms_document_id, invoice.dms_archive_status == "archived" or invoice.dms_archived_at is not None),
        (invoice.dvelop_document_id, invoice.archived_at is not None),
    ):
        identity = str(identity or "").strip()
        if archived and identity and identity.lower() != "unknown" and not any(entry["id"] == identity for entry in entries.values()):
            entries[("", "", identity)] = {"id": identity, "hostname": "", "repository": ""}
    return list(entries.values())


def queue_charge_deletion_notice(invoice, documents, actor):
    if not invoice.is_external_charge:
        return None
    archived = archived_charge_documents(invoice, documents)
    if not archived:
        return None
    try:
        recipient = validate_debug_email_address(settings.get(SettingKeys.EXTERNAL_CHARGE_DELETION_ADMIN_EMAIL))
        if not recipient:
            raise ValueError()
    except ValueError as exc:
        raise ValueError(
            "Bitte unter Einstellungen → E-Mail eine gültige Administrator-E-Mail für die DMS-Löschung von Weiterbelastungen hinterlegen. Der Vorgang wurde nicht gelöscht."
        ) from exc
    references = []
    for document in archived:
        references.append(f"DMS-Dokumentnummer: {document['id']}")
        if document["hostname"]:
            references.append(f"DMS-Server: {document['hostname']}")
        if document["repository"]:
            references.append(f"DMS-Repository: {document['repository']}")
        references.append("")
    source = invoice.external_charge
    body = (
        "Eine Weiterbelastung wurde in der Anwendung gelöscht.\n\n"
        f"Vorgang: {invoice.id} ({invoice.public_id})\n"
        f"Fremdrechnung: {invoice.reference_number or 'Ohne Nummer'}\n"
        f"Fremdfirma: {(source.supplier_name or '') if source else ''}\n"
        f"Empfänger: {invoice.recipient_name or ''}\n"
        f"Gelöscht durch: {actor.display_name} ({actor.email or ''})\n\n"
        + "\n".join(references)
        + "\nBitte löschen Sie die oben genannten Weiterbelastungsdokumente manuell im DMS.\n"
        "Die Anwendung besitzt keine Löschberechtigung im DMS und soll diese auch nicht erhalten. "
        "Sie hat die Dokumente im DMS nicht gelöscht.\n"
        "Eine eventuell eingelesene ursprüngliche Fremdrechnung ist nicht Gegenstand dieser Löschaufforderung."
    )
    item = WorkflowNotification(notification_key=f"external-charge-deleted:{invoice.public_id}", kind="external_charge_deleted", payload={
        "invoice_id": invoice.id, "invoice_public_id": invoice.public_id,
        "recipient": recipient, "requested_by_user_id": actor.id, "dms_documents": archived,
        "subject": f"Weiterbelastung {invoice.id} gelöscht: DMS-Dokumente manuell löschen",
        "body": body,
    })
    db.session.add(item)
    db.session.flush()
    audit("external_charge.dms_deletion_requested", "invoice", invoice.id, {
        "notification_id": item.id, "recipient": recipient, "dms_documents": archived,
    })
    return item
