from hashlib import sha256
from io import BytesIO

from flask import make_response, send_file
from PIL import Image, ImageOps, UnidentifiedImageError


def update_category_icon(category, upload, remove=False):
    data = None
    if upload and upload.filename:
        source = upload.read(1_048_577)
        if len(source) > 1_048_576:
            raise ValueError("Das Symbol darf höchstens 1 MB groß sein.")
        try:
            with Image.open(BytesIO(source)) as image:
                if image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 16_000_000:
                    raise ValueError("Bitte ein PNG-, JPEG- oder WebP-Bild mit höchstens 16 Megapixeln auswählen.")
                image = ImageOps.exif_transpose(image).convert("RGBA")
                image.thumbnail((256, 256))
                output = BytesIO()
                image.save(output, format="PNG")
                data = output.getvalue()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError("Das Symbol konnte nicht als Bild gelesen werden.") from exc
    if remove:
        category.icon_data = category.icon_version = None
    if data is not None:
        category.icon_data = data
        category.icon_version = sha256(data).hexdigest()


def category_icon_response(category):
    if category.icon_data:
        response = send_file(BytesIO(category.icon_data), mimetype="image/png", etag=category.icon_version)
    else:
        response = make_response("", 204)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
