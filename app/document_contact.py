def document_contact_phone(document, fallback: str | None = None) -> str:
    caseworker = getattr(document, "responsible_user", None) or getattr(document, "created_by", None)
    phone = str(getattr(caseworker, "phone", None) or "").strip()
    return phone or str(fallback or "").strip()
