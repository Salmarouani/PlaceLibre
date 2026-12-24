"""Index MongoDB, écriture idempotente des billets et agrégations."""
from datetime import datetime, timezone
from config import db, redis
from inventory import key

def create_indexes():
    # Dernière barrière anti-survente : une place par événement.
    db.tickets.create_index([("event_id", 1), ("seat_id", 1)], unique=True)
    db.events.create_index("room_id")
    db.events.create_index("status")
    db.events.create_index("date")

def persist_ticket(ticket):
    """Le même ticket peut être rejoué sans créer de doublon."""
    doc = {
        "_id": ticket["id"], "event_id": ticket["event_id"],
        "seat_id": ticket["seat_id"], "price_cents": ticket["price_cents"],
        "issued_at": datetime.fromtimestamp(ticket["issued_at_ms"]/1000, timezone.utc),
        "used": False, "used_at": None,
    }
    db.tickets.update_one({"_id": doc["_id"]}, {"$setOnInsert": doc}, upsert=True)
    # Ne retirer le message qu'après confirmation de l'écriture MongoDB.
    redis.hdel(key(ticket["event_id"], "pending"), ticket["id"])

def statistics(include_test=True):
    """MongoDB : un document de résultat pour chaque événement."""
    match_stage = {} if include_test else {"test_only": {"$ne": True}}
    pipeline = []
    if match_stage:
        pipeline.append({"$match": match_stage})
    pipeline.extend([
        {"$lookup": {"from": "tickets", "localField": "_id",
                     "foreignField": "event_id", "as": "tickets"}},
        {"$project": {
            "_id": 0, "event_id": "$_id", "name": 1, "capacity": 1,
            "kind": 1, "date": 1, "city": 1, "venue": 1,
            "status": {"$ifNull": ["$status", "active"]},
            "test_only": {"$ifNull": ["$test_only", False]},
            "inventory_initialized": {"$ifNull": ["$inventory_initialized", False]},
            "sold": {"$size": "$tickets"},
            "revenue_cents": {"$sum": "$tickets.price_cents"},
            "checked_in": {"$size": {"$filter": {"input": "$tickets", "as": "t",
                                                "cond": {"$eq": ["$$t.used", True]}}}},
        }},
        {"$addFields": {"occupancy_pct": {"$cond": [
            {"$gt": ["$capacity", 0]},
            {"$round": [{"$multiply": [{"$divide": ["$sold", "$capacity"]}, 100]}, 2]},
            0
        ]}}},
        {"$sort": {"name": 1}},
    ])
    return list(db.events.aggregate(pipeline))

def event_section_stats(event_id):
    """Agrégation MongoDB des ventes et recettes par section pour un événement."""
    pipeline = [
        {"$match": {"event_id": event_id}},
        {"$project": {
            "section": {"$arrayElemAt": [{"$split": ["$seat_id", "-"]}, 0]},
            "price_cents": 1,
            "used": 1,
        }},
        {"$group": {
            "_id": "$section",
            "sold": {"$sum": 1},
            "revenue_cents": {"$sum": "$price_cents"},
            "checked_in": {"$sum": {"$cond": [{"$eq": ["$used", True]}, 1, 0]}},
        }},
        {"$project": {
            "_id": 0, "section": "$_id", "sold": 1,
            "revenue_cents": 1, "checked_in": 1,
        }},
        {"$sort": {"section": 1}},
    ]
    return list(db.tickets.aggregate(pipeline))
