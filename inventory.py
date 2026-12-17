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
