"""Application Flask : pages web, API REST et contrôle des billets."""
from datetime import datetime, timezone
from io import BytesIO
import hmac
import re
import qrcode
from flask import Flask, jsonify, render_template, request, send_file, url_for
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from config import db, STAFF_PIN, PUBLIC_URL
import inventory
from models import statistics

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16_384

def fail(code, status=400):
    return jsonify(ok=False, code=code), status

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

@app.errorhandler(PyMongoError)
@app.errorhandler(RedisError)
def db_error(exc):
    app.logger.exception("Erreur base de données")
    return fail("DATABASE_UNAVAILABLE", 503)

@app.get("/")
def home():
    return render_template("index.html")

@app.get("/control")
def control_page():
    return render_template("index.html", control=True)

@app.get("/api/events")
def events():
    return jsonify(list(db.events.find({"test_only": False}, {"inventory_initialized": 0})))

@app.get("/api/events/<event_id>")
def event(event_id):
    e = db.events.find_one({"_id": event_id}, {"inventory_initialized": 0})
    if e is None:
        return fail("EVENT_NOT_FOUND", 404)
    room = db.rooms.find_one({"_id": e["room_id"]})
    state = inventory.availability(event_id)
    if not state["ok"]:
        return reply(state)
    return jsonify(ok=True, event=e, room=room, inventory=state)

@app.post("/api/events/<event_id>/queue")
def join_queue(event_id):
    if not db.events.find_one({"_id": event_id}, {"_id": 1}):
        return fail("EVENT_NOT_FOUND", 404)
    return reply(inventory.join(event_id), 201)

@app.get("/api/events/<event_id>/queue/<token>")
def queue_status(event_id, token):
    if not token_valid(token):
        return fail("INVALID_TOKEN")
    return reply(inventory.status(event_id, token))

@app.post("/api/events/<event_id>/reserve")
def reserve(event_id):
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
    e = db.events.find_one({"_id": doc["event_id"]}, {"name": 1, "date": 1})
    doc["event_name"] = e["name"] if e else doc["event_id"]
    doc["event_date"] = e["date"] if e else ""
    doc["qr_url"] = url_for("qr", ticket_id=ticket_id)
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

@app.post("/api/control")
def control_ticket():
    # PIN de démonstration, fourni par l'agent dans l'en-tête.
    if not hmac.compare_digest(request.headers.get("X-Staff-Pin", "").encode("utf-8"), STAFF_PIN.encode("utf-8")):
        return fail("UNAUTHORIZED", 403)
    body = data()
    ticket_id, event_id = body.get("ticket_id"), body.get("event_id")
    if not token_valid(ticket_id) or not isinstance(event_id, str) or not event_id:
        return fail("INVALID_INPUT")
    # Une seule requête atomique : deux scans parallèles, un seul succès.
    doc = db.tickets.find_one_and_update(
        {"_id": ticket_id, "event_id": event_id, "used": False},
        {"$set": {"used": True, "used_at": datetime.now(timezone.utc)}},
        return_document=ReturnDocument.AFTER)
    if doc is not None:
        return jsonify(ok=True, code="VALID", seat_id=doc["seat_id"])
    existing = db.tickets.find_one({"_id": ticket_id})
    if not existing:
        return fail("TICKET_NOT_FOUND", 404)
    if existing["event_id"] != event_id:
        return fail("WRONG_EVENT", 409)
    return fail("ALREADY_USED", 409)

@app.get("/api/stats")
def stats():
    return jsonify(statistics())

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True)
