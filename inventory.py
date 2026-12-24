"""API Python courte autour du script Lua exécuté dans Redis."""
import json
from pathlib import Path
from uuid import uuid4
from config import redis, HOLD_MS, ADMISSION_LIMIT, ADMISSION_MS

KEY_NAMES = ("ready", "available", "prices", "queue", "waiting",
             "admitted", "holds", "expiry", "sold", "confirmed", "pending")
script = redis.register_script((Path(__file__).parent / "lua/inventory.lua").read_text(encoding="utf-8"))

def key(event_id, name):
    return f"event:{{{event_id}}}:{name}"

def run(event_id, operation, *args):
    raw = script(keys=[key(event_id, name) for name in KEY_NAMES],
                 args=[operation, *args])
    return json.loads(raw)

def initialize(event_id, seats):
    return run(event_id, "init", json.dumps(seats))

def join(event_id):
    return run(event_id, "join", uuid4().hex)

def status(event_id, token):
    return run(event_id, "status", token)

def tick(event_id):
    return run(event_id, "tick", ADMISSION_LIMIT, ADMISSION_MS)

def reserve(event_id, token, seat=""):
    return run(event_id, "reserve", token, seat, HOLD_MS)

def confirm(event_id, token):
    return run(event_id, "confirm", token, uuid4().hex, event_id)

def availability(event_id):
    data = run(event_id, "availability")
    if data.get("ok"):
        # Le cjson de Redis peut encoder un tableau vide comme {}.
        data["available"] = list(data.get("available") or [])
        data["remaining"] = len(data["available"])
    return data

def seat_states(event_id):
    """Retourne les identifiants des places temporairement réservées et vendues."""
    sold_seats = redis.hkeys(key(event_id, "sold"))
    held_seats = []
    for raw in redis.hvals(key(event_id, "holds")):
        try:
            item = json.loads(raw)
            if item.get("seat"):
                held_seats.append(item["seat"])
        except (ValueError, TypeError):
            continue
    return {"held_seats": held_seats, "sold_seats": sold_seats}

def is_ready(event_id):
    return bool(redis.exists(key(event_id, "ready")))

def summary(event_id):
    """Compteurs Redis légers sans transférer toute la liste des places libres."""
    ready = bool(redis.exists(key(event_id, "ready")))
    if not ready:
        return {
            "ready": False, "remaining": 0, "held": 0, "sold": 0,
            "waiting": 0, "admitted": 0, "pending": 0,
        }
    pipe = redis.pipeline(transaction=False)
    pipe.zcard(key(event_id, "available"))
    pipe.hlen(key(event_id, "holds"))
    pipe.hlen(key(event_id, "sold"))
    pipe.llen(key(event_id, "queue"))
    pipe.zcard(key(event_id, "admitted"))
    pipe.hlen(key(event_id, "pending"))
    remaining, held, sold, waiting, admitted, pending = pipe.execute()
    return {
        "ready": True, "remaining": int(remaining), "held": int(held),
        "sold": int(sold), "waiting": int(waiting),
        "admitted": int(admitted), "pending": int(pending),
    }

def update_prices(event_id, seats):
    """Met à jour les tarifs Redis de façon atomique si aucune vente/réservation n'existe."""
    return run(event_id, "update_prices", json.dumps(seats))

def delete_event_keys(event_id):
    """Supprime les clés Redis d'un événement (rollback d'init ou suppression vérifiée)."""
    return redis.delete(*(key(event_id, name) for name in KEY_NAMES))
