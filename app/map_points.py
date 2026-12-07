from hashlib import sha256
from io import BytesIO
import math

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_jwt_extended import jwt_required
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import defer

from .api import current_api_user
from .audit import audit
from .auth import admin_required
from .extensions import db
from .models import MapPoint


map_points_admin_bp = Blueprint("map_points_admin", __name__, url_prefix="/admin/map-points")
map_points_api_bp = Blueprint("map_points_api", __name__, url_prefix="/api/map-points")


def serialize_map_point(item):
    return {
        "id": item.id,
        "title": item.title,
        "description": item.description,
        "latitude": item.latitude,
        "longitude": item.longitude,
        "logo_path": f"/api/map-points/{item.id}/logo/{item.logo_version}" if item.logo_version else None,
    }


def normalized_logo(upload):
    data = upload.read(1_048_577)
    if len(data) > 1_048_576:
        raise ValueError("Das Logo darf höchstens 1 MB groß sein.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 16_000_000:
                raise ValueError("Bitte ein PNG-, JPEG- oder WebP-Bild mit höchstens 16 Megapixeln auswählen.")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            image.thumbnail((256, 256))
            output = BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Die Logodatei konnte nicht als Bild gelesen werden.") from exc


def save_map_point(item):
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    if not title or len(title) > 200 or len(description) > 2000:
        raise ValueError("Bitte eine Bezeichnung mit höchstens 200 Zeichen und eine Beschreibung mit höchstens 2000 Zeichen angeben.")
    try:
        latitude = float(request.form.get("latitude", "").replace(",", "."))
        longitude = float(request.form.get("longitude", "").replace(",", "."))
    except ValueError as exc:
        raise ValueError("Bitte gültige Koordinaten angeben.") from exc
    if not math.isfinite(latitude) or not -90 <= latitude <= 90 or not math.isfinite(longitude) or not -180 <= longitude <= 180:
        raise ValueError("Der Breitengrad muss zwischen −90 und 90 und der Längengrad zwischen −180 und 180 liegen.")
    logo = request.files.get("logo")
    logo_data = normalized_logo(logo) if logo and logo.filename else None
    item.title, item.description = title, description or None
    item.latitude, item.longitude = latitude, longitude
    item.active = request.form.get("active") == "yes"
    if request.form.get("remove_logo") == "yes":
        item.logo_data = item.logo_version = None
    if logo_data is not None:
        item.logo_data = logo_data
        item.logo_version = sha256(logo_data).hexdigest()


@map_points_admin_bp.get("")
@admin_required
def index():
    return render_template("admin/map_points.html", items=MapPoint.query.options(defer(MapPoint.logo_data)).order_by(MapPoint.title, MapPoint.id).all())


@map_points_admin_bp.route("/new", methods=["GET", "POST"])
@map_points_admin_bp.route("/<int:point_id>/edit", methods=["GET", "POST"])
@admin_required
def edit(point_id=None):
    item = db.get_or_404(MapPoint, point_id) if point_id is not None else MapPoint(active=True)
    if request.method == "POST":
        try:
            save_map_point(item)
            db.session.add(item)
            db.session.flush()
            audit("map_point.update" if point_id else "map_point.create", "map_point", item.id, {"title": item.title, "active": item.active})
            db.session.commit()
            flash("Kartenpunkt gespeichert.", "success")
            return redirect(url_for("map_points_admin.index"))
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return render_template("admin/map_point_form.html", item=item), 400
    return render_template("admin/map_point_form.html", item=item)


@map_points_admin_bp.post("/<int:point_id>/delete")
@admin_required
def delete(point_id):
    item = db.get_or_404(MapPoint, point_id)
    audit("map_point.delete", "map_point", item.id, {"title": item.title})
    db.session.delete(item)
    db.session.commit()
    flash("Kartenpunkt gelöscht.", "success")
    return redirect(url_for("map_points_admin.index"))


def logo_response(item, version):
    if not item.logo_data or item.logo_version != version:
        abort(404)
    response = send_file(BytesIO(item.logo_data), mimetype="image/png", etag=item.logo_version, max_age=86400)
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@map_points_admin_bp.get("/<int:point_id>/logo/<version>")
@admin_required
def admin_logo(point_id, version):
    return logo_response(db.get_or_404(MapPoint, point_id), version)


@map_points_api_bp.get("")
@jwt_required()
def points():
    current_api_user()
    items = MapPoint.query.options(defer(MapPoint.logo_data)).filter_by(active=True).order_by(MapPoint.title, MapPoint.id).all()
    return jsonify(items=[serialize_map_point(item) for item in items])


@map_points_api_bp.get("/<int:point_id>/logo/<version>")
@jwt_required()
def mobile_logo(point_id, version):
    current_api_user()
    item = db.get_or_404(MapPoint, point_id)
    if not item.active:
        abort(404)
    return logo_response(item, version)
