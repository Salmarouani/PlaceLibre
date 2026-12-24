"""Tests d'intégration de l'espace administrateur et de la gestion des événements.

Lancer depuis la racine (avec web + worker + MongoDB + Redis démarrés) :
    python -m tests.test_admin_integration
Ou via Docker :
    docker compose exec web python -m tests.test_admin_integration
"""
import json
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from config import ADMIN_PASSWORD, STAFF_PIN, db, redis
import inventory

BASE = "http://127.0.0.1:5000"


def call(method, path, body=None, headers=None):
    req = Request(
        BASE + path,
        method=method,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.load(resp)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def wait_for(fn, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("Attente dépassée")


def run():
    admin_headers = {"X-Admin-Key": ADMIN_PASSWORD}
    created_event_id = None
    created_room_id = None
    empty_event_id = None

    try:
        # 1. Protection des routes admin
        status, body = call("GET", "/api/admin/dashboard")
        assert status == 401 and body["code"] == "ADMIN_UNAUTHORIZED", (status, body)
        status, body = call("POST", "/api/admin/events", {"name": "Intrus"})
        assert status == 401, (status, body)
        print("OK : routes administrateur protégées sans authentification.")

        # 2. Validation backend stricte
        status, body = call("POST", "/api/admin/events", {
            "name": "Invalide",
            "kind": "Inconnu",
            "date": "2027-05-01 20:00",
            "city": "Casablanca",
            "room_mode": "new",
            "new_room": {"name": "Salle X", "sections": [{"name": "VIP", "rows": 1, "seats_per_row": 2, "price_mad": 100}]},
        }, admin_headers)
        assert status == 400 and body["code"] == "INVALID_CATEGORY", (status, body)
        print("OK : validation backend rejette les données invalides.")

        # 3. Création d'un événement avec nouvelle salle personnalisée
        unique_name = f"Test Admin Gala {uuid4().hex[:6]}"
        status, res = call("POST", "/api/admin/events", {
            "name": unique_name,
            "description": "Événement de test automatisé.",
            "kind": "Festival",
            "date": "2027-06-15 21:00",
            "city": "Tanger",
            "venue": "Scène du Détroit",
            "room_mode": "new",
            "new_room": {
                "name": f"Salle Tanger {uuid4().hex[:5]}",
                "sections": [
                    {"name": "VIP", "rows": 1, "seats_per_row": 2, "price_mad": 500},
                    {"name": "STANDARD", "rows": 2, "seats_per_row": 3, "price_mad": 150.50},
                ],
            },
        }, admin_headers)
        assert status == 201 and res["ok"], (status, res)
        created_event_id = res["event"]["_id"]
        created_room_id = res["room"]["_id"]
        assert res["initialized_seats"] == 8
        assert res["event"]["tariffs"]["VIP"] == 50000
        assert res["event"]["tariffs"]["STANDARD"] == 15050
        print("OK : création événement + salle personnalisée + prix en centimes.")

        # 4. Vérification MongoDB & Redis & visibilité catalogue
        assert db.rooms.find_one({"_id": created_room_id}) is not None
        assert db.events.find_one({"_id": created_event_id})["inventory_initialized"] is True
        assert inventory.is_ready(created_event_id)
        avail = inventory.availability(created_event_id)
        assert avail["remaining"] == 8
        status, catalog = call("GET", "/api/events")
        assert status == 200 and any(e["_id"] == created_event_id for e in catalog)
        print("OK : événement persisté dans MongoDB, initialisé dans Redis et visible dans le catalogue.")

        # 5. Mise à jour des tarifs autorisée avant toute vente
        status, upd = call("PATCH", f"/api/admin/events/{created_event_id}", {
            "tariffs_mad": {"VIP": 550, "STANDARD": 160},
        }, admin_headers)
        assert status == 200 and upd["event"]["tariffs"]["VIP"] == 55000
        assert redis.hget(inventory.key(created_event_id, "prices"), "VIP-01-01") == "55000"
        print("OK : mise à jour atomique des tarifs autorisée avant toute vente.")

        # 6. Parcours complet sur le nouvel événement : file -> réserve -> confirme -> QR -> contrôle
        status, q = call("POST", f"/api/events/{created_event_id}/queue", {})
        assert status == 201
        tok = q["token"]
        wait_for(lambda: call("GET", f"/api/events/{created_event_id}/queue/{tok}")[1].get("state") == "ADMITTED")
        status, hold_res = call("POST", f"/api/events/{created_event_id}/reserve", {"token": tok, "seat": "VIP-01-01"})
        assert status == 201 and hold_res["reservation"]["price_cents"] == 55000
        assert "server_time" in hold_res and "remaining_ms" in hold_res
        status, conf_res = call("POST", f"/api/events/{created_event_id}/confirm", {"token": tok})
        assert status == 202
        tid = conf_res["ticket"]["id"]
        wait_for(lambda: db.tickets.find_one({"_id": tid}) is not None)
        with urlopen(f"{BASE}/api/tickets/{tid}/qr", timeout=10) as qr_resp:
            assert qr_resp.read(8) == b"\x89PNG\r\n\x1a\n"
        status, ctrl = call("POST", "/api/control", {"ticket_id": tid, "event_id": created_event_id}, {"X-Staff-Pin": STAFF_PIN})
        assert status == 200 and ctrl["code"] == "VALID"
        print("OK : réservation, confirmation, QR code et contrôle sur le nouvel événement.")

        # 7. Verrouillage des tarifs, capacité et suppression après vente
        status, lock_res = call("PATCH", f"/api/admin/events/{created_event_id}", {
            "tariffs_mad": {"VIP": 999, "STANDARD": 200},
        }, admin_headers)
        assert status == 409 and lock_res["code"] == "TARIFFS_LOCKED", (status, lock_res)
        status, cap_res = call("PATCH", f"/api/admin/events/{created_event_id}", {"capacity": 999}, admin_headers)
        assert status == 409 and cap_res["code"] == "STRUCTURAL_CHANGE_FORBIDDEN", (status, cap_res)
        status, del_res = call("DELETE", f"/api/admin/events/{created_event_id}", headers=admin_headers)
        assert status == 409 and del_res["code"] == "EVENT_HAS_ACTIVITY", (status, del_res)
        print("OK : modification tarifaire/structurelle et suppression bloquées après vente.")

        # 8. Dashboard & stats détaillées
        status, dash = call("GET", "/api/admin/dashboard", headers=admin_headers)
        assert status == 200 and dash["kpis"]["total_events"] >= 1
        status, detail = call("GET", f"/api/admin/events/{created_event_id}/stats", headers=admin_headers)
        assert status == 200 and detail["event"]["sold_count"] == 1
        assert detail["event"]["revenue_cents"] == 55000
        print("OK : tableau de bord et statistiques détaillées cohérents.")

        # 9. Fermeture / archivage bloque les nouvelles files d'attente
        status, st = call("POST", f"/api/admin/events/{created_event_id}/status", {"status": "closed"}, admin_headers)
        assert status == 200 and st["event"]["status"] == "closed"
        status, blocked = call("POST", f"/api/events/{created_event_id}/queue", {})
        assert status == 409 and blocked["code"] == "EVENT_CLOSED"
        print("OK : événement fermé refusant les nouvelles réservations.")

        # 10. Création puis suppression autorisée d'un événement sans activité
        status, empty_res = call("POST", "/api/admin/events", {
            "name": f"Event Vide {uuid4().hex[:6]}",
            "kind": "Conférence",
            "date": "2027-07-01 10:00",
            "city": "Rabat",
            "venue": "Salle Test",
            "room_mode": "existing",
            "room_id": created_room_id,
            "tariffs_mad": {"VIP": 200, "STANDARD": 100},
        }, admin_headers)
        assert status == 201
        empty_event_id = empty_res["event"]["_id"]
        status, del_ok = call("DELETE", f"/api/admin/events/{empty_event_id}", headers=admin_headers)
        assert status == 200 and del_ok["deleted"] is True
        empty_event_id = None
        print("OK : suppression autorisée pour un événement sans réservation ni billet.")

    finally:
        # Nettoyage ciblé des données de test uniquement.
        for eid in (created_event_id, empty_event_id):
            if eid:
                db.tickets.delete_many({"event_id": eid})
                db.events.delete_one({"_id": eid})
                inventory.delete_event_keys(eid)
        if created_room_id:
            db.rooms.delete_one({"_id": created_room_id})


if __name__ == "__main__":
    run()
