from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass

from flask import current_app, g, get_flashed_messages, request, template_rendered
from flask_login import login_user
from flask_sqlalchemy.session import Session
from flask_wtf.csrf import generate_csrf
from sqlalchemy import event
from werkzeug.http import parse_options_header
from werkzeug.test import EnvironBuilder

from app.audit import audit
from app.extensions import db

from .actions import ACTIONS
from .forms import form_data
from .state import Rejected

MAX_DOWNLOAD = 32 * 1024 * 1024


@dataclass(frozen=True)
class Download:
    name: str
    content: bytes


class BatchSession(Session):
    saved = False

    def commit(self):
        self.flush()
        self.saved = True


@contextmanager
def batch_transaction():
    db.session.remove()
    session = BatchSession(db)
    db.session.registry.set(session)
    transaction = session.begin()
    try:
        with ExitStack() as cleanup:
            g.inspection_batch_cleanup = cleanup
            yield
            if not transaction.is_active:
                raise Rejected("Die Webanwendung hat die Sammeländerung abgebrochen.")
            transaction.commit()
            cleanup.pop_all()
    finally:
        g.pop("inspection_batch_cleanup", None)
        db.session.remove()


@contextmanager
def observe(command, operation):
    session = db.session()
    details = {}

    def on_commit(transaction):
        if not operation:
            raise Rejected("Die Abfrage darf keine Änderung speichern.")
        if not transaction.in_nested_transaction() and "committed" not in details:
            audit(
                "machma_mcp.inspection",
                "safety_inspection",
                operation,
                {"action": command.action, "ids": command.ids},
            )

    def committed(transaction):
        if not transaction.in_nested_transaction():
            details["committed"] = True

    def rendered(sender, template, context, **extra):
        if command.action == "surcharge_import":
            details["preview"] = context.get("preview")

    if isinstance(session, BatchSession):
        transaction = session.get_transaction()
        session.saved = False
        yield details
        if not transaction.is_active:
            raise Rejected("Die Webanwendung hat die Änderung abgelehnt. Bitte die Eingaben prüfen.")
        if session.saved:
            on_commit(session)
            committed(session)
        return

    event.listen(session, "before_commit", on_commit)
    event.listen(session, "after_commit", committed)
    try:
        with template_rendered.connected_to(rendered, current_app._get_current_object()):
            yield details
    finally:
        event.remove(session, "before_commit", on_commit)
        event.remove(session, "after_commit", committed)


def respond(response, details, operation):
    status = response.status_code
    if status in {401, 403, 404}:
        raise Rejected("Webaktion nicht erlaubt oder Objekt nicht verfügbar.")
    if status >= 500:
        raise Rejected("Webaktion fehlgeschlagen. Stand vor erneutem Versuch in MachMa! prüfen.")
    messages = get_flashed_messages(with_categories=True)
    successes = [str(text)[:500] for level, text in messages if level in {"success", "info"}]
    if operation:
        if not details.get("committed") and not successes:
            raise Rejected(
                "MachMa! hat die Änderung nicht bestätigt. Bitte Eingaben und Objektstatus prüfen."
            )
        warned = status >= 400 or any(level in {"danger", "warning", "error"} for level, _ in messages)
        outcome = {
            "Status": "Ergebnis in MachMa! prüfen. Nicht wiederholen." if warned else "Bestätigt",
            "Speicherung": bool(details.get("committed")),
            "Meldungen": successes,
            "Vorgang": operation,
        }
        if response.is_json:
            result = response.get_json()
            outcome["Ergebnis"] = result
            if result.get("status") in {"skipped", "unresolved"}:
                outcome.update(Status="Keine Koordinatenänderung", Speicherung=False)
        return outcome
    if status >= 400:
        raise Rejected("Die Angaben oder die Datei wurden von MachMa! abgelehnt.")
    if "preview" in details:
        if details["preview"] is None:
            raise Rejected("Die Importprüfung ist fehlgeschlagen.")
        return {"Importvorschau": details["preview"]}
    if response.is_json:
        return {"Ergebnis": response.get_json()}
    if status == 204:
        return {"Ergebnis": "Kein Symbol hinterlegt."}
    disposition, options = parse_options_header(response.headers.get("Content-Disposition", ""))
    if not disposition and response.mimetype != "image/png":
        raise Rejected("Unerwartetes Antwortformat.")
    if response.content_length and response.content_length > MAX_DOWNLOAD:
        raise Rejected("Datei über 32 MiB bitte im Web abrufen.")
    content = bytearray()
    for chunk in response.iter_encoded():
        content.extend(chunk)
        if len(content) > MAX_DOWNLOAD:
            raise Rejected("Datei über 32 MiB bitte im Web abrufen.")
    return Download(options.get("filename", "Symbol.png"), bytes(content))


def dispatch(command, actor, data, upload=None, operation=None):
    spec = ACTIONS[command.action]
    if (spec.mode == "write") != bool(operation) or not spec.endpoint:
        raise Rejected("Falscher Aufruftyp.")
    method = "GET" if spec.mode == "get" else "POST"
    params, body = form_data(command, data, actor.id, upload)
    adapter = current_app.url_map.bind("localhost")
    path = adapter.build(spec.endpoint, params, method=method)
    if adapter.match(path, method=method) != (spec.endpoint, params):
        raise Rejected("Ziel der Webaktion ist nicht eindeutig.")
    builder = EnvironBuilder(
        path=path,
        method=method,
        headers={"User-Agent": "MachMa-MCP"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
        **body,
    )
    with closing(builder), current_app.request_context(builder.get_environ()), ExitStack() as resources:
        if request.endpoint != spec.endpoint or not login_user(actor, remember=False, fresh=True):
            raise Rejected("MachMa!-Konto nicht verfügbar.")
        if method == "POST":
            g.pop(current_app.config["WTF_CSRF_FIELD_NAME"], None)
            g.pop("csrf_valid", None)
            request.environ["HTTP_X_CSRFTOKEN"] = generate_csrf()
        with observe(command, operation) as details:
            response = resources.enter_context(closing(current_app.full_dispatch_request()))
        return respond(response, details, operation)
