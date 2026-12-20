import asyncio
import json
import logging
import os
import pwd
import socket
import struct
import sys

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from app import create_app
from app.extensions import db
from reporting_mcp.identity import EntraVerifier, Identity

from ..core.contract import MAX_MESSAGE, SOCKET, Envelope
from .service import Inspections
from .state import Rejected

logger = logging.getLogger("machma.inspections")


class Worker:
    def __init__(self, service, uid):
        self.service = service
        self.uid = uid
        self.verifier = EntraVerifier(service.identity)
        self.lock = asyncio.Lock()

    async def process(self, raw):
        request = Envelope.model_validate_json(raw)
        token = await self.verifier.verify_token(request.token)
        if not token or self.service.identity.write_scope not in token.scopes:
            raise Rejected("Die Schreibberechtigung fehlt oder ist abgelaufen.")
        return await asyncio.to_thread(self.service.run, request.method, request.payload)

    async def handle(self, reader, writer):
        try:
            peer = writer.get_extra_info("socket")
            _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != self.uid:
                return
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\n"), 5)
                if self.lock.locked():
                    raise Rejected(
                        "Eine andere Aktion läuft. Bitte den Stand vor einem erneuten Versuch prüfen."
                    )
                async with self.lock:
                    result = await self.process(raw)
                    reply = {"result": result}
            except Rejected as exc:
                reply = {"error": str(exc)}
            except (ValidationError, json.JSONDecodeError, UnicodeError, asyncio.LimitOverrunError):
                reply = {"error": "Die Eingaben sind ungültig. Bitte den Aktionskatalog prüfen."}
            except (TimeoutError, asyncio.IncompleteReadError):
                return
            except (
                SQLAlchemyError,
                HTTPException,
                RuntimeError,
                TypeError,
                ValueError,
                LookupError,
                ArithmeticError,
                OSError,
            ) as exc:
                logger.error("Verkehrssicherung fehlgeschlagen (%s)", type(exc).__name__)
                reply = {"error": "Ergebnis unklar. Vor einem erneuten Versuch in MachMa! nachsehen."}
            writer.write(json.dumps(reply, ensure_ascii=False, allow_nan=False).encode() + b"\n")
            await writer.drain()
        except OSError:
            logger.warning("Verbindung zum Lesedienst unterbrochen")
        finally:
            writer.close()


async def serve():
    identity = Identity.from_environment()
    if not identity.inspections:
        raise RuntimeError("Schreibdienst nicht aktiviert.")
    if os.geteuid() in (0, pwd.getpwnam("datlaeuft_mcp").pw_uid):
        raise RuntimeError("Bitte ein separates Anwendungskonto für den Schreibdienst wählen.")
    if os.getenv("LISTEN_PID") != str(os.getpid()) or os.getenv("LISTEN_FDS") != "1":
        raise RuntimeError("Der Schreibdienst benötigt genau einen systemd-Socket.")
    listener = socket.socket(fileno=3)
    if listener.family != socket.AF_UNIX or listener.getsockname() != SOCKET:
        raise RuntimeError("Unerwarteter Dienstsocket.")
    app = create_app(require_wattnu=True)
    with app.app_context():
        if db.session.execute(db.text("SELECT DATABASE()")).scalar_one() != "wattnu":
            raise RuntimeError("Unerwartete Datenbank.")
        if (
            app.secret_key in (None, "", "bootstrap")
            or app.config.get("LOGIN_DISABLED")
            or app.debug
            or app.testing
            or not app.config.get("WTF_CSRF_ENABLED", True)
            or not app.config.get("WTF_CSRF_CHECK_DEFAULT", True)
        ):
            raise RuntimeError("Bitte die Produktivkonfiguration prüfen.")
    allow_apply = os.environ.get("MCP_ENABLE_INSPECTION_APPLY", "0")
    if allow_apply not in {"0", "1"}:
        raise RuntimeError("MCP_ENABLE_INSPECTION_APPLY muss 0 oder 1 sein.")
    service = Inspections(app, identity, allow_apply=allow_apply == "1")
    worker = Worker(service, pwd.getpwnam("datlaeuft_mcp").pw_uid)
    options = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}
    server = await asyncio.start_unix_server(
        worker.handle, sock=listener, limit=MAX_MESSAGE, backlog=5, **options
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
