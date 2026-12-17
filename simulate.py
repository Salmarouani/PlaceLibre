"""5 000 clients HTTP logiques concurrents : file, réserve, confirme.

Usage Docker : docker compose exec web python simulate.py
Le test utilise exclusivement test-charge (1 000 places).
"""
import argparse
import asyncio
from collections import Counter
import random
import time
import aiohttp

from config import db
import inventory

async def simulate(base, buyers, connections, event_id):
    connector = aiohttp.TCPConnector(limit=connections)
    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        async def call(method, path, body=None):
            async with session.request(method, base + "/api" + path, json=body) as response:
                return await response.json()

        before = await call("GET", f"/events/{event_id}")
        if not before.get("ok"):
            raise RuntimeError(before)
        state = before["inventory"]
        capacity = before["event"]["capacity"]
        if not before["event"].get("test_only"):
            raise RuntimeError("Utilisez uniquement un événement de test.")
        if (state["sold"] or state["held"] or state["waiting"] or state["admitted"]
                or state["pending"] or state["remaining"] != capacity
                or db.tickets.count_documents({"event_id": event_id})):
            raise RuntimeError("Le test exige un événement vierge. Voir README pour réinitialiser.")
        prefix = f"/events/{event_id}"
        start = time.perf_counter()
        gate = asyncio.Event()

        async def buyer(number):
            # Toutes les tâches attendent le même signal de départ.
            await gate.wait()
            try:
                result = await call("POST", prefix+"/queue", {})
                if not result.get("ok"):
                    return result.get("code", "QUEUE_ERROR"), None
                token = result["token"]
                deadline = time.monotonic()+240
                while True:
                    state = await call("GET", prefix+"/queue/"+token)
                    if not state.get("ok"):
                        return state.get("code", "STATUS_ERROR"), None
                    if state["state"] == "ADMITTED":
                        break
                    if state["state"] != "WAITING" or time.monotonic() >= deadline:
                        return "QUEUE_TIMEOUT", None
                    await asyncio.sleep(random.uniform(0.7, 1.7))
                res = await call("POST", prefix+"/reserve", {"token": token})
                if not res.get("ok"):
                    return res.get("code", "RESERVE_ERROR"), None
                sale = await call("POST", prefix+"/confirm", {"token": token})
                if not sale.get("ok"):
                    return sale.get("code", "CONFIRM_ERROR"), None
                return "CONFIRMED", sale["ticket"]["id"]
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                return "HTTP_ERROR", None

        tasks = [asyncio.create_task(buyer(i)) for i in range(buyers)]
        print(f"Départ : {buyers} acheteurs logiques, {connections} connexions HTTP max, {capacity} places.")
        gate.set()
        outcomes = await asyncio.gather(*tasks)
        elapsed = time.perf_counter()-start
        counts = Counter(status for status, _ in outcomes)
        confirmed = [tid for status, tid in outcomes if status=="CONFIRMED"]
        print("Résultats HTTP :", dict(counts), "| Durée :", round(elapsed, 2), "s")
        # Attendre les écritures du worker dans MongoDB.
        deadline = time.monotonic()+90
        while inventory.availability(event_id)["pending"] and time.monotonic()<deadline:
            await asyncio.sleep(.5)
        final = inventory.availability(event_id)
        pipeline = [{"$match":{"event_id":event_id}},
                    {"$group":{"_id":"$seat_id","n":{"$sum":1}}},
                    {"$group":{"_id":None,"distinct":{"$sum":1},
                               "tickets":{"$sum":"$n"},"max_per_seat":{"$max":"$n"}}}]
        rows = list(db.tickets.aggregate(pipeline))
        result = rows[0] if rows else {"tickets":0,"distinct":0,"max_per_seat":0}
        print("Redis :", {k:v for k,v in final.items() if k!="available"})
        print("MongoDB :", result)
        expected = min(buyers, capacity)
        mongo_ids = {doc["_id"] for doc in db.tickets.find({"event_id":event_id},{"_id":1})}
        checks = {
            "Aucune place vendue deux fois": result["max_per_seat"]<=1 and result["tickets"]==result["distinct"],
            "Capacité respectée": result["tickets"]<=capacity and final["sold"]<=capacity,
            "Conservation du stock": final["remaining"]+final["held"]+final["sold"]==capacity,
            "Redis et MongoDB synchronisés": final["pending"]==0 and final["sold"]==result["tickets"],
            "Billets confirmés uniques et persistés": len(confirmed)==len(set(confirmed)) and set(confirmed)==mongo_ids,
            "Volume de ventes attendu atteint": result["tickets"]==expected and counts["CONFIRMED"]==expected,
            "Autres acheteurs refusés normalement": counts["NO_SEAT"]==buyers-expected,
        }
        for label, ok in checks.items():
            print(("OK" if ok else "ECHEC"), "-", label)
        print("Durée totale avec persistance :", round(time.perf_counter()-start,2), "s")
        if not all(checks.values()):
            raise SystemExit(1)

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:5000")
    parser.add_argument("--buyers", type=int, default=5000)
    parser.add_argument("--connections", type=int, default=200)
    parser.add_argument("--event", default="test-charge")
    args=parser.parse_args()
    if args.buyers<=0 or args.connections<=0:
        parser.error("buyers et connections doivent être positifs.")
    asyncio.run(simulate(args.url.rstrip("/"), args.buyers, args.connections, args.event))
