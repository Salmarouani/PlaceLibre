"""Admission FIFO, libération des places expirées et reprise de l'outbox."""
import json
import time
import logging
from config import db, redis
from inventory import tick, key
from models import persist_ticket

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

cursors = {}

def process_event(event_id):
    result = tick(event_id)
    if not result["ok"]:
        return
    # HSCAN évite de charger tous les billets en attente d'un seul coup.
    cursor, messages = redis.hscan(key(event_id, "pending"), cursor=cursors.get(event_id, 0), count=100)
    cursors[event_id] = cursor
    for payload in messages.values():
        try:
            persist_ticket(json.loads(payload))
        except Exception:
            # Le message demeure dans Redis : nouvelle tentative au prochain tour.
            logging.exception("Écriture billet impossible pour %s", event_id)

def main():
    logging.info("Worker démarré")
    while True:
        try:
            for event in db.events.find({"inventory_initialized": {"$ne": False}}, {"_id": 1}):
                process_event(event["_id"])
        except Exception:
            logging.exception("Bases momentanément indisponibles")
            time.sleep(1)
        time.sleep(0.15)

if __name__ == "__main__":
    main()
