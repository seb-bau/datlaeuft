import binascii
import json
import secrets
import time
from base64 import b64decode, b64encode
from dataclasses import dataclass

from .state import Rejected
from .web import Download

TTL = 300
CAPACITY = 48 * 1024 * 1024
MAX_UPLOAD = 5 * 1024 * 1024
PAGE_SIZE = 12000


@dataclass
class Entry:
    owner: tuple
    expires: float
    kind: str
    value: object
    size: int


class Session:
    def __init__(self):
        self.items = {}

    def expire(self):
        for key in list(self.items):
            if self.items[key].expires <= time.monotonic():
                del self.items[key]

    def put(self, owner, kind, value, size):
        self.expire()
        if len(self.items) >= 48 or sum(entry.size for entry in self.items.values()) + size > CAPACITY:
            raise Rejected("Zwischenspeicher belegt. Bitte nach fünf Minuten erneut versuchen.")
        handle = secrets.token_hex(16)
        self.items[handle] = Entry(owner, time.monotonic() + TTL, kind, value, size)
        return handle

    def get(self, owner, kind, handle, *, take=False):
        self.expire()
        entry = self.items.get(handle)
        if not entry or entry.owner != owner or entry.kind != kind:
            raise Rejected("Vorgang fehlt, ist abgelaufen oder bereits verbraucht. Bitte Stand prüfen.")
        if take:
            del self.items[handle]
        return entry.value

    def upload(self, owner, chunk):
        try:
            content = b64decode(chunk.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise Rejected("Ungültige Base64-Daten.") from None
        name, previous = (chunk.filename, b"")
        if chunk.upload_id:
            name, previous = self.get(owner, "upload", chunk.upload_id)
        if name != chunk.filename or chunk.offset != len(previous) or not content:
            raise Rejected("Dateiname oder Position stimmt nicht.")
        data = previous + content
        if len(data) > MAX_UPLOAD:
            raise Rejected("Die Datei darf höchstens 5 MiB groß sein.")
        if chunk.upload_id:
            if sum(entry.size for entry in self.items.values()) + len(content) > CAPACITY:
                raise Rejected("Zwischenspeicher belegt.")
            handle = chunk.upload_id
            self.items[handle] = Entry(owner, time.monotonic() + TTL, "upload", (name, data), len(data))
        else:
            handle = self.put(owner, "upload", (name, data), len(data))
        return {"upload_id": handle, "offset": len(data)}

    def deliver(self, owner, result):
        if isinstance(result, Download):
            size = len(result.content)
        else:
            result = json.dumps(result, ensure_ascii=False, default=str, allow_nan=False)
            size = len(result.encode())
            if size <= 22000:
                return json.loads(result)
        handle = self.put(owner, "result", result, size)
        return self.page(owner, handle, 0)

    def page(self, owner, handle, offset):
        data = self.get(owner, "result", handle)
        if isinstance(data, Download):
            size = len(data.content)
            result = {
                "Dateiname": data.name,
                "Bytes": size,
                "content_base64": b64encode(data.content[offset : offset + PAGE_SIZE]).decode(),
            }
        else:
            size = len(data)
            result = {"JSON-Abschnitt": data[offset : offset + PAGE_SIZE]}
        if offset > size:
            raise Rejected("Ungültige Position.")
        return {
            **result,
            "result_id": handle,
            "offset": offset + PAGE_SIZE if offset + PAGE_SIZE < size else None,
        }
