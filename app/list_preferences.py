import json
from uuid import uuid4

from flask import jsonify, request
from flask_login import current_user
from werkzeug.datastructures import MultiDict

from .extensions import db
from .models import User


def saved_list_preferences(view):
    preferences = current_user.web_list_preferences
    value = preferences.get(view) if isinstance(preferences, dict) else None
    return value if isinstance(value, dict) else {}


def list_filter_args(view, names):
    if request.args.get("reset") == "1":
        return MultiDict()
    explicit = any(name in request.args for name in names)
    saved = {} if explicit or request.args.get("dashboard") else saved_list_preferences(view).get("filters", {})
    result = MultiDict()
    for name in names:
        values = request.args.getlist(name) if name in request.args else saved.get(name, []) if isinstance(saved, dict) else []
        if isinstance(values, str):
            values = [values]
        if isinstance(values, list):
            cleaned = [value[:500] for value in values if isinstance(value, str)]
            if cleaned:
                result.setlist(name, cleaned)
    return result


def save_list_preferences(view, section, value, *, reset=False, version=None):
    user = User.query.filter_by(id=current_user.id).populate_existing().with_for_update().one()
    preferences = dict(user.web_list_preferences) if isinstance(user.web_list_preferences, dict) else {}
    previous = preferences.get(view, {})
    selected = {} if reset or not isinstance(previous, dict) else dict(previous)
    if section == "table" and version != selected.get("table_version", ""):
        db.session.rollback()
        return False
    if reset or (section == "filters" and selected.get("filters") != value):
        selected["table_version"] = uuid4().hex
        if isinstance(selected.get("table"), dict):
            selected["table"] = {**selected["table"], "start": 0}
    selected[section] = value
    if preferences.get(view) != selected:
        preferences[view] = selected
        user.web_list_preferences = preferences
        db.session.commit()
    return True


def save_list_filters(view, filters):
    if request.args.get("dashboard"):
        return
    if request.args.get("reset") == "1" or any(name in request.args for name in filters):
        save_list_preferences(view, "filters", filters, reset=request.args.get("reset") == "1")


def table_state_response(view):
    payload = request.get_json(silent=True)
    state = payload.get("state") if isinstance(payload, dict) else None
    if not isinstance(state, dict) or len(json.dumps(state)) > 64000:
        return jsonify(message="Die Tabellenfilter sind ungültig oder zu umfangreich."), 400
    if not save_list_preferences(view, "table", state, version=payload.get("version", "")):
        return jsonify(message="Die Filter wurden inzwischen zurückgesetzt. Bitte die Seite neu laden."), 409
    response = jsonify(saved=True)
    response.headers["Cache-Control"] = "private, no-store"
    return response
