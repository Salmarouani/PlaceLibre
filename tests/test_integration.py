"""Démonstration automatique des propriétés, sur un événement jetable.
Lancer depuis la racine : python -m tests.test_integration
Nécessite web + worker + MongoDB + Redis démarrés.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4
from config import db, redis, STAFF_PIN
import inventory
from models import create_indexes

BASE="http://127.0.0.1:5000/api"

def call(method,path,body=None,headers=None):
    req=Request(BASE+path, method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={"Content-Type":"application/json", **(headers or {})})
    try:
        with urlopen(req,timeout=10) as resp: return json.load(resp)
    except HTTPError as exc: return json.load(exc)

def wait_for(fn, seconds=15):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        value=fn()
        if value: return value
        time.sleep(.1)
    raise AssertionError("Attente dépassée")

def run():
    create_indexes()
    eid="test-integrite-"+uuid4().hex[:10]
    prefix=f"/events/{eid}"
    seats=[{"id":f"A-{i}","section":"STANDARD","row":1,"number":i} for i in range(1,4)]
    db.rooms.insert_one({"_id":eid,"name":"Salle test","capacity":3,"sections":["STANDARD"],"seats":seats})
    db.events.insert_one({"_id":eid,"room_id":eid,"name":"Test intégrité","kind":"Test",
                         "capacity":3,"date":"2027-01-01","test_only":True,
                         "inventory_initialized":True,"tariffs":{"STANDARD":10000}})
    try:
        assert inventory.initialize(eid,[{"id":s["id"],"price":10000} for s in seats])["ok"]
        tokens=[call("POST",prefix+"/queue",{})["token"] for _ in range(20)]
        wait_for(lambda:all(call("GET",prefix+"/queue/"+t)["state"]=="ADMITTED" for t in tokens))
        with ThreadPoolExecutor(max_workers=20) as pool:
            results=list(pool.map(lambda t:call("POST",prefix+"/reserve",{"token":t,"seat":"A-1"}),tokens))
        winners=[i for i,r in enumerate(results) if r.get("ok")]
        assert len(winners)==1, results
        winner=tokens[winners[0]]
        assert inventory.availability(eid)["held"]==1
        print("OK : 20 acheteurs en compétition, une seule réservation.")
        retry=call("POST",prefix+"/reserve",{"token":winner,"seat":"A-2"})
        assert retry["reservation"]["seat"]=="A-1"
        print("OK : la répétition d'une réservation ne bloque pas une seconde place.")
        with ThreadPoolExecutor(max_workers=2) as pool:
            sales=list(pool.map(lambda _:call("POST",prefix+"/confirm",{"token":winner}),range(2)))
        ids={r["ticket"]["id"] for r in sales}
        assert len(ids)==1
        tid=ids.pop()
        wait_for(lambda:db.tickets.count_documents({"event_id":eid})==1)
        assert inventory.availability(eid)["sold"]==1
        print("OK : confirmation concurrente idempotente, un billet MongoDB.")
        # Vérifier le PNG généré, sans dépendance supplémentaire.
        with urlopen(BASE+"/tickets/"+tid+"/qr",timeout=10) as response:
            assert response.read(8)==b"\x89PNG\r\n\x1a\n"
        print("OK : génération du QR code.")
        other=next(t for t in tokens if t!=winner)
        # Réservation de 800 ms pour tester l'expiration rapidement.
        assert inventory.run(eid,"reserve",other,"A-2",800)["ok"]
        wait_for(lambda:"A-2" in inventory.availability(eid)["available"])
        assert not call("POST",prefix+"/confirm",{"token":other})["ok"]
        print("OK : expiration, restitution et refus de confirmation tardive.")
        headers={"X-Staff-Pin":STAFF_PIN}
        wrong=call("POST","/control",{"ticket_id":tid,"event_id":"autre"},headers)
        assert wrong["code"]=="WRONG_EVENT"
        with ThreadPoolExecutor(max_workers=2) as pool:
            scans=list(pool.map(lambda _:call("POST","/control",{"ticket_id":tid,"event_id":eid},headers),range(2)))
        assert sorted(r["code"] for r in scans)==["ALREADY_USED","VALID"]
        print("OK : deux scans concurrents, une seule entrée autorisée.")
        row=next(r for r in call("GET","/stats") if r["event_id"]==eid)
        assert row["sold"]==1 and row["revenue_cents"]==10000 and row["checked_in"]==1
        assert row["occupancy_pct"]==33.33
        print("OK : agrégation MongoDB correcte (1/3, 100 MAD, 1 entrée).")
    finally:
        # Supprimer uniquement les données de notre propre événement temporaire.
        db.events.delete_one({"_id":eid})
        db.tickets.delete_many({"event_id":eid})
        db.rooms.delete_one({"_id":eid})
        redis.delete(*(inventory.key(eid,n) for n in inventory.KEY_NAMES))

if __name__=="__main__":
    run()
