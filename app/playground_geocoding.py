import math
import re

from flask import current_app
from itsdangerous import BadSignature, URLSafeSerializer
import requests

from .audit import audit
from .extensions import db
from .geocoding import geocode_address
from .models import Playground, SafetyInspectionJob, WowiBuilding, utc_now
from .settings import SettingKeys, settings


def normalized_address(value):
    return re.sub(r"[\s,;]+", " ", value or "").strip().casefold()


def coordinate_pair(latitude, longitude):
    return (
        latitude is not None and longitude is not None
        and math.isfinite(latitude) and math.isfinite(longitude)
        and -90 <= latitude <= 90 and -180 <= longitude <= 180
    )


def geocoding_is_available():
    return bool(settings.get(SettingKeys.GEOCODING_ENABLED) and settings.get(SettingKeys.GEOAPIFY_API_KEY).strip())


def playground_coordinate_token(playground):
    signer = URLSafeSerializer(current_app.secret_key, salt="playground-coordinates")
    return signer.dumps([playground.id, playground.latitude, playground.longitude])


def check_playground_coordinate_token(playground, token):
    if not token:
        return
    signer = URLSafeSerializer(current_app.secret_key, salt="playground-coordinates")
    try:
        previous = signer.loads(token)
    except BadSignature:
        raise ValueError("Die GPS-Ausgangsdaten sind ungültig. Bitte die Seite neu laden.") from None
    if previous != [playground.id, playground.latitude, playground.longitude]:
        raise ValueError("Die GPS-Koordinaten wurden zwischenzeitlich geändert. Bitte die Seite neu laden.")


def geocoding_interval_ms():
    value = float(settings.get(SettingKeys.GEOCODING_REQUEST_INTERVAL_SECONDS))
    return max(0, value * 1000) if math.isfinite(value) else 250


def coordinate_source(playground):
    building = WowiBuilding.query.filter_by(
        erp_id=playground.building_erp_id,
        economic_unit_erp_id=playground.economic_unit_erp_id,
        active=True,
    ).one_or_none() if playground.building_erp_id is not None else None
    address = (playground.address or "").strip()
    if building and (not address or normalized_address(address) == normalized_address(building.address)):
        if coordinate_pair(building.latitude, building.longitude):
            return "building", building.address, (building.latitude, building.longitude)
        if not address:
            address = (building.address or "").strip()
    return "geoapify", address, None


def update_open_playground_coordinates(playground, previous_coordinates=(None, None)):
    updated = []
    jobs = SafetyInspectionJob.query.filter(
        SafetyInspectionJob.playground_id == playground.id,
        SafetyInspectionJob.status.in_({"planned", "in_progress"}),
    ).order_by(SafetyInspectionJob.id).with_for_update().all()
    for job in jobs:
        if (
            job.economic_unit_erp_id != playground.economic_unit_erp_id
            or job.building_erp_id != playground.building_erp_id
            or normalized_address(job.object_address) != normalized_address(playground.address)
            or (job.latitude, job.longitude) not in {(None, None), previous_coordinates}
            or (job.latitude, job.longitude) == (playground.latitude, playground.longitude)
        ):
            continue
        job.latitude, job.longitude = playground.latitude, playground.longitude
        job.updated_at = utc_now()
        updated.append(job.id)
    return updated


def _snapshot(playground):
    return playground.revision, playground.economic_unit_erp_id, playground.building_erp_id, playground.address, playground.updated_at


def fill_playground_coordinates(playground_id, expected_revision, actor_user_id):
    playground = db.get_or_404(Playground, playground_id)
    if playground.latitude is not None or playground.longitude is not None:
        return {"status": "skipped", "message": "Vorhandene oder unvollständige Koordinaten beibehalten.", "latitude": playground.latitude, "longitude": playground.longitude}
    if playground.revision != expected_revision:
        return {"status": "skipped", "message": "Stammdaten inzwischen geändert. Bitte die Seite neu laden."}
    snapshot = _snapshot(playground)
    source, address, coordinates = coordinate_source(playground)
    if coordinates is None and not address:
        return {"status": "unresolved", "message": "Keine nutzbare Adresse oder Gebäudeposition vorhanden."}
    if coordinates is None and not geocoding_is_available():
        return {"status": "unresolved", "message": "Geoapify ist nicht aktiviert oder der API-Schlüssel fehlt."}
    db.session.rollback()
    if coordinates is None:
        try:
            coordinates = geocode_address(address, require_precise=True)
        except requests.RequestException as exc:
            current_app.logger.warning("playground_geocoding_unavailable playground_id=%s error_type=%s", playground_id, type(exc).__name__)
            raise GeocodingUnavailable("Der Geocoding-Dienst ist momentan nicht verfügbar oder sein Anfragelimit wurde erreicht. Bitte später fortsetzen.") from None
        except (ValueError, TypeError):
            coordinates = None, None
    if not coordinate_pair(*coordinates):
        return {"status": "unresolved", "source": source, "message": "Keine ausreichend genaue Position gefunden. Bitte manuell prüfen."}
    playground = db.session.get(Playground, playground_id, with_for_update=True, populate_existing=True)
    if playground is None:
        return {"status": "skipped", "message": "Der Spielplatz existiert nicht mehr."}
    if _snapshot(playground) != snapshot or playground.latitude is not None or playground.longitude is not None:
        return {"status": "skipped", "message": "Stammdaten oder Koordinaten inzwischen geändert. Bestehende Werte beibehalten."}
    if coordinate_source(playground) != (source, address, coordinates if source == "building" else None):
        return {"status": "skipped", "message": "Die zugrunde liegenden Gebäudedaten wurden geändert. Bitte erneut prüfen."}
    playground.latitude, playground.longitude = coordinates
    updated_jobs = update_open_playground_coordinates(playground)
    audit("playground.coordinates_filled", "playground", playground.id, {
        "reason": "Fehlende GPS-Koordinaten automatisch ergänzt",
        "source": source, "address": address, "latitude": coordinates[0], "longitude": coordinates[1],
        "updated_job_ids": updated_jobs,
    }, actor_user_id=actor_user_id)
    message = "Gebäudeposition übernommen" if source == "building" else "Adressposition ermittelt"
    return {"status": "updated", "source": source, "message": f"{message}; {len(updated_jobs)} offene Prüfungen aktualisiert.", "latitude": coordinates[0], "longitude": coordinates[1]}


class GeocodingUnavailable(Exception):
    pass
