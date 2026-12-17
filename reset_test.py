"""Réinitialiser UNIQUEMENT test-charge pour réexécuter simulate.py.
Arrêter web et worker avant d'utiliser ce script.
"""
import argparse
from config import db, redis
from inventory import KEY_NAMES, key, initialize

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--yes", action="store_true", help="Confirme la suppression des billets du test")
    args=p.parse_args()
    if not args.yes:
        p.error("Ajoutez --yes et arrêtez d'abord web et worker.")
    eid="test-charge"
    event=db.events.find_one({"_id":eid,"test_only":True})
    if event is None:
        raise RuntimeError("Événement de test introuvable. Lancez seed.py.")
    r=db.rooms.find_one({"_id":event["room_id"]})
    # Le marqueur MongoDB reste true : si interruption, fermeture des ventes.
    redis.delete(*(key(eid,n) for n in KEY_NAMES))
    db.tickets.delete_many({"event_id":eid})
    result=initialize(eid,[{"id":s["id"],"price":event["tariffs"][s["section"]]} for s in r["seats"]])
    if not result["ok"]:
        raise RuntimeError(result)
    print("Événement de test réinitialisé :",result["capacity"],"places.")

if __name__=="__main__":
    main()
