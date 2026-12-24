"""Jeu de démonstration : trois plans différents et un événement de charge."""
from config import db, redis
from inventory import initialize, key
from models import create_indexes

def room(room_id, name, sections):
    seats = []
    for section, rows, width in sections:
        for row in range(1, rows+1):
            for n in range(1, width+1):
                seats.append({"id": f"{section}-{row:02}-{n:02}", "section": section,
                              "row": row, "number": n})
    return {"_id": room_id, "name": name, "sections": [s[0] for s in sections],
            "seats": seats, "capacity": len(seats)}

def main():
    db.command("ping")
    redis.ping()
    create_indexes()
    rooms = [
        room("arena", "Arena de Casablanca", [("VIP", 2, 10), ("STANDARD", 10, 10)]),
        room("stade", "Stade Atlas", [("TRIBUNE", 10, 20), ("VIRAGE", 5, 20)]),
        room("theatre", "Théâtre des Arts", [("ORCHESTRE", 4, 8), ("BALCON", 2, 8)]),
        room("charge", "Grande salle de test", [("STANDARD", 20, 50)]),
    ]
    for r in rooms:
        db.rooms.update_one({"_id": r["_id"]}, {"$setOnInsert": r}, upsert=True)
    events = [
        ("concert", "Concert Atlas Live", "Concert", "2027-02-20 20:00", "arena",
         {"VIP": 45000, "STANDARD": 20000}, False, "Casablanca", "Arena de Casablanca",
         "Une soirée live exceptionnelle mêlant sonorités modernes et classiques sous un show lumineux immersif."),
        ("match", "Coupe des Étoiles", "Match", "2027-03-06 18:00", "stade",
         {"TRIBUNE": 15000, "VIRAGE": 9000}, False, "Rabat", "Stade Atlas",
         "Un choc sportif électrique en tribune et virage. Réservez votre siège en temps réel sans risque de survente."),
        ("spectacle", "Soirée théâtre", "Spectacle", "2027-03-12 19:30", "theatre",
         {"ORCHESTRE": 18000, "BALCON": 12000}, False, "Marrakech", "Théâtre des Arts",
         "Une mise en scène contemporaine élégante et captivante dans une salle acoustique d'exception."),
        ("test-charge", "Simulation 5000 acheteurs", "Test", "2027-04-01 12:00", "charge",
         {"STANDARD": 10000}, True, "Lab", "Grande salle de test",
         "Événement dédié au test de charge de 5 000 acheteurs concurrents."),
    ]
    for eid, name, kind, date, rid, tariffs, test_only, city, venue, desc in events:
        r = db.rooms.find_one({"_id": rid})
        doc = {"_id": eid, "name": name, "kind": kind, "date": date,
               "room_id": rid, "capacity": r["capacity"], "tariffs": tariffs,
               "test_only": test_only, "inventory_initialized": False,
               "city": city, "venue": venue, "description": desc, "status": "active"}
        db.events.update_one({"_id": eid}, {"$setOnInsert": doc}, upsert=True)
        e = db.events.find_one({"_id": eid})
        if redis.exists(key(eid, "ready")):
            print(eid, ": inventaire existant conservé")
            continue
        # Fermer les ventes si l'inventaire Redis a disparu après initialisation.
        if e["inventory_initialized"] or db.tickets.count_documents({"event_id": eid}):
            raise RuntimeError(f"Inventaire Redis manquant pour {eid}. Ne pas le recréer automatiquement.")
        # Marqueur avant init (si panne ici, intervention manuelle nécessaire).
        db.events.update_one({"_id": eid}, {"$set": {"inventory_initialized": True}})
        r = db.rooms.find_one({"_id": e["room_id"]})
        seats = [{"id": s["id"], "price": e["tariffs"][s["section"]]} for s in r["seats"]]
        result = initialize(eid, seats)
        if not result["ok"]:
            raise RuntimeError(result)
        print(eid, ":", result["capacity"], "places initialisées")
    print("Données prêtes.")

if __name__ == "__main__":
    main()
