"""Application Flask : pages web, API REST, administration et contrôle des billets."""
from datetime import datetime, timezone
from functools import wraps
import hmac
from io import BytesIO
import re

from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
import qrcode

from config import db, STAFF_PIN, PUBLIC_URL, ADMIN_USER, ADMIN_PASSWORD, SECRET_KEY, MAX_UPLOAD_BYTES
import inventory
from models import statistics
from services import events as event_service
from services.events import EventServiceError

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def fail(code, status=400, message=None, **extra):
    payload = {"ok": False, "code": code}
    if message:
        payload["message"] = message
    payload.update(extra)
    return jsonify(payload), status


def reply(result, success=200):
    if result.get("ok"):
        return jsonify(result), success
    code = result["code"]
    return fail(code, 503 if code == "NOT_READY" else 409)


def token_valid(token):
    return isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token) is not None


def data():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def is_admin_authenticated():
    if session.get("admin_authenticated") is True:
        return True
    header_key = request.headers.get("X-Admin-Key", "")
    if header_key and hmac.compare_digest(header_key.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8")):
        return True
    return False


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_admin_authenticated():
            return fail("ADMIN_UNAUTHORIZED", 401, "Authentification administrateur requise.")
        return fn(*args, **kwargs)
    return wrapper


def ensure_event_open(event_id):
    e = db.events.find_one({"_id": event_id}, {"_id": 1, "status": 1, "inventory_initialized": 1})
    if e is None:
        return None, fail("EVENT_NOT_FOUND", 404, "Événement introuvable.")
    status = e.get("status", "active")
    if status in event_service.CLOSED_STATUSES or not e.get("inventory_initialized", True):
        return None, fail("EVENT_CLOSED", 409, "Cet événement n'est plus ouvert à la réservation.")
    return e, None


@app.errorhandler(EventServiceError)
def service_error(exc):
    return fail(exc.code, exc.status, exc.message, details=exc.details)


@app.errorhandler(PyMongoError)
@app.errorhandler(RedisError)
def db_error(exc):
    app.logger.exception("Erreur base de données")
    return fail("DATABASE_UNAVAILABLE", 503, "Base de données momentanément indisponible.")


@app.errorhandler(413)
def payload_too_large(exc):
    return fail("FILE_TOO_LARGE", 413, "Le fichier envoyé dépasse la taille maximale autorisée.")


# --- Pages HTML ---

@app.get("/")
def home():
    return render_template("index.html", control=False, initial_page="home")


@app.get("/events")
def events_page():
    return render_template("index.html", control=False, initial_page="events")


@app.get("/tickets")
def my_tickets_page():
    return render_template("index.html", control=False, initial_page="my-tickets")


@app.get("/control")
def control_page():
    return render_template("index.html", control=True, initial_page="control")


@app.get("/admin")
def admin_page():
    return render_template(
        "admin.html",
        authenticated=is_admin_authenticated(),
        admin_user=session.get("admin_user") if is_admin_authenticated() else None,
    )


@app.get("/admin/create")
def admin_create_page():
    if not is_admin_authenticated():
        return redirect(url_for("admin_page", next="/admin/create"))
    return render_template(
        "create_event.html",
        categories=list(event_service.ALLOWED_CATEGORIES),
        admin_user=session.get("admin_user"),
    )


# --- API publique ---

@app.get("/api/events")
def events():
    include_closed = request.args.get("include_closed") == "1"
    items = event_service.list_public_events(
        query=request.args.get("q", ""),
        kind=request.args.get("kind", ""),
        city=request.args.get("city", ""),
        date_filter=request.args.get("date", ""),
        include_closed=include_closed,
    )
    return jsonify(items)


@app.get("/api/events/<event_id>")
def event(event_id):
    e = db.events.find_one({"_id": event_id}, {"inventory_initialized": 0})
    if e is None:
        return fail("EVENT_NOT_FOUND", 404, "Événement introuvable.")
    room = db.rooms.find_one({"_id": e["room_id"]})
    state = inventory.availability(event_id)
    if not state["ok"]:
        return reply(state)
    # Distinguer les places temporairement réservées (orange) et vendues (gris) sur le plan.
    extra_states = inventory.seat_states(event_id)
    state["held_seats"] = extra_states["held_seats"]
    state["sold_seats"] = extra_states["sold_seats"]
    enriched = event_service.enrich_event(e, room_doc=room, redis_info={
        "ready": True,
        "remaining": state["remaining"],
        "held": state["held"],
        "sold": state["sold"],
        "waiting": state["waiting"],
        "admitted": state["admitted"],
        "pending": state["pending"],
    })
    return jsonify(ok=True, event=enriched, room=room, inventory=state)


@app.post("/api/events/<event_id>/queue")
def join_queue(event_id):
    _, err = ensure_event_open(event_id)
    if err:
        return err
    return reply(inventory.join(event_id), 201)


@app.get("/api/events/<event_id>/queue/<token>")
def queue_status(event_id, token):
    if not token_valid(token):
        return fail("INVALID_TOKEN")
    return reply(inventory.status(event_id, token))


@app.post("/api/events/<event_id>/reserve")
def reserve(event_id):
    _, err = ensure_event_open(event_id)
    if err:
        return err
    body = data()
    token, seat = body.get("token"), body.get("seat", "")
    if not token_valid(token) or not isinstance(seat, str) or len(seat) > 50:
        return fail("INVALID_INPUT")
    return reply(inventory.reserve(event_id, token, seat), 201)


@app.post("/api/events/<event_id>/confirm")
def confirm(event_id):
    token = data().get("token")
    if not token_valid(token):
        return fail("INVALID_TOKEN")
    result = inventory.confirm(event_id, token)
    # Acceptée par Redis ; l'outbox sera écrite par le worker dans MongoDB.
    return reply(result, 202)


@app.get("/api/tickets/<ticket_id>")
def ticket(ticket_id):
    if not token_valid(ticket_id):
        return fail("INVALID_TOKEN")
    doc = db.tickets.find_one({"_id": ticket_id})
    if not doc:
        return fail("TICKET_NOT_FOUND", 404)
    e = db.events.find_one({"_id": doc["event_id"]})
    room = db.rooms.find_one({"_id": e["room_id"]}, {"name": 1, "venue": 1, "city": 1}) if e else None
    legacy = event_service.LEGACY_METADATA.get(doc["event_id"], {})
    doc["event_name"] = e["name"] if e else doc["event_id"]
    doc["event_date"] = e.get("date", "") if e else ""
    doc["event_kind"] = e.get("kind", "") if e else ""
    doc["room_name"] = room["name"] if room else ""
    doc["venue"] = (e.get("venue") if e else "") or (room.get("venue") if room else "") or (room["name"] if room else legacy.get("venue", ""))
    doc["city"] = (e.get("city") if e else "") or (room.get("city") if room else "") or legacy.get("city", "")
    doc["cover_image"] = (e.get("cover_image") if e else "") or event_service.default_cover(doc["event_kind"])
    parts = doc["seat_id"].split("-")
    doc["seat_section"] = parts[0] if len(parts) >= 1 else ""
    doc["seat_row"] = parts[1] if len(parts) >= 2 else ""
    doc["seat_number"] = parts[2] if len(parts) >= 3 else ""
    doc["qr_url"] = url_for("qr", ticket_id=ticket_id)
    if doc.get("issued_at"):
        doc["issued_at"] = doc["issued_at"].isoformat()
    if doc.get("used_at"):
        doc["used_at"] = doc["used_at"].isoformat()
    return jsonify(ok=True, ticket=doc)


@app.get("/api/tickets/<ticket_id>/qr")
def qr(ticket_id):
    if not token_valid(ticket_id) or not db.tickets.find_one({"_id": ticket_id}, {"_id": 1}):
        return fail("TICKET_NOT_FOUND", 404)
    # Scanner ce lien ouvre le formulaire de contrôle, sans consommer le billet.
    payload = f"{PUBLIC_URL}/control?ticket={ticket_id}"
    img = qrcode.make(payload)
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png", max_age=0)


@app.get("/api/control/events")
def control_events():
    return jsonify(event_service.list_public_events(include_closed=True))


@app.post("/api/control")
def control_ticket():
    # PIN de démonstration, fourni par l'agent dans l'en-tête.
    if not hmac.compare_digest(request.headers.get("X-Staff-Pin", "").encode("utf-8"), STAFF_PIN.encode("utf-8")):
        return fail("UNAUTHORIZED", 403, "Code agent incorrect.")
    body = data()
    ticket_id, event_id = body.get("ticket_id"), body.get("event_id")
    if not token_valid(ticket_id) or not isinstance(event_id, str) or not event_id:
        return fail("INVALID_INPUT", 400, "Identifiant du billet ou événement invalide.")
    # Une seule requête atomique : deux scans parallèles, un seul succès.
    now = datetime.now(timezone.utc)
    doc = db.tickets.find_one_and_update(
        {"_id": ticket_id, "event_id": event_id, "used": False},
        {"$set": {"used": True, "used_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is not None:
        e = db.events.find_one({"_id": event_id}, {"name": 1})
        return jsonify(
            ok=True,
            code="VALID",
            seat_id=doc["seat_id"],
            price_cents=doc.get("price_cents", 0),
            event_name=e["name"] if e else event_id,
            checked_at=now.isoformat(),
        )
    existing = db.tickets.find_one({"_id": ticket_id})
    if not existing:
        return fail("TICKET_NOT_FOUND", 404, "Billet introuvable dans la base de données.")
    if existing["event_id"] != event_id:
        actual = db.events.find_one({"_id": existing["event_id"]}, {"name": 1})
        return fail(
            "WRONG_EVENT",
            409,
            "Ce billet est associé à un autre événement.",
            actual_event_id=existing["event_id"],
            actual_event_name=actual["name"] if actual else existing["event_id"],
            seat_id=existing["seat_id"],
        )
    used_at = existing.get("used_at")
    return fail(
        "ALREADY_USED",
        409,
        "Ce billet a déjà été validé : entrée refusée.",
        seat_id=existing["seat_id"],
        used_at=used_at.isoformat() if used_at else None,
    )


@app.get("/api/stats")
def stats():
    return jsonify(statistics())


# --- API Administration (authentification serveur obligatoire) ---

@app.get("/api/admin/session")
def admin_session():
    auth = is_admin_authenticated()
    return jsonify(ok=True, authenticated=auth, user=session.get("admin_user") if auth else None)


@app.post("/api/admin/login")
def admin_login():
    body = data()
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    user_ok = hmac.compare_digest(username.encode("utf-8"), ADMIN_USER.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))
    if not (user_ok and pass_ok):
        return fail("INVALID_CREDENTIALS", 401, "Identifiants administrateur incorrects.")
    session.clear()
    session["admin_authenticated"] = True
    session["admin_user"] = ADMIN_USER
    return jsonify(ok=True, authenticated=True, user=ADMIN_USER)


@app.post("/api/admin/logout")
def admin_logout():
    session.clear()
    return jsonify(ok=True, authenticated=False)


@app.get("/api/admin/dashboard")
@require_admin
def admin_dashboard():
    include_test = request.args.get("include_test", "1") != "0"
    return jsonify(ok=True, **event_service.admin_dashboard_data(include_test=include_test))


@app.get("/api/admin/rooms")
@require_admin
def admin_rooms():
    return jsonify(ok=True, rooms=event_service.list_rooms())


@app.post("/api/admin/rooms")
@require_admin
def admin_create_room():
    room_doc = event_service.create_room(data())
    return jsonify(ok=True, room=event_service.room_summary(room_doc, events_count=0)), 201


@app.get("/api/admin/events")
@require_admin
def admin_events():
    include_test = request.args.get("include_test", "1") != "0"
    dashboard = event_service.admin_dashboard_data(include_test=include_test)
    return jsonify(ok=True, events=dashboard["events"])


@app.post("/api/admin/events")
@require_admin
def admin_create_event():
    result = event_service.create_event_with_inventory(data())
    return jsonify(ok=True, **result), 201


@app.get("/api/admin/events/<event_id>/stats")
@require_admin
def admin_event_stats(event_id):
    return jsonify(ok=True, **event_service.get_event_detailed_stats(event_id))


@app.patch("/api/admin/events/<event_id>")
@app.put("/api/admin/events/<event_id>")
@require_admin
def admin_update_event(event_id):
    updated = event_service.update_event(event_id, data())
    return jsonify(ok=True, event=updated)


@app.post("/api/admin/events/<event_id>/status")
@require_admin
def admin_event_status(event_id):
    new_status = str(data().get("status", "")).strip()
    updated = event_service.change_event_status(event_id, new_status)
    return jsonify(ok=True, event=updated)


@app.delete("/api/admin/events/<event_id>")
@require_admin
def admin_delete_event(event_id):
    result = event_service.delete_event(event_id)
    return jsonify(ok=True, **result)


@app.post("/api/admin/upload")
@require_admin
def admin_upload_cover():
    if "file" not in request.files:
        return fail("INVALID_IMAGE", 400, "Aucun fichier transmis.")
    url = event_service.save_cover_upload(request.files["file"])
    return jsonify(ok=True, url=url), 201


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True)
