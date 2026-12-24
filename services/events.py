"""Logique métier : validation, création, mise à jour et suppression sécurisées
des événements et des salles, avec coordination défensive MongoDB / Redis.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import math
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from config import db, redis, UPLOAD_DIR, MAX_UPLOAD_BYTES
import inventory
from models import event_section_stats

ALLOWED_CATEGORIES = ("Concert", "Sport", "Théâtre", "Festival", "Conférence", "Autre")
ALLOWED_STATUSES = ("active", "closed", "archived")
CLOSED_STATUSES = ("closed", "archived", "initializing", "init_failed")

MAX_SECTIONS = 20
MAX_ROWS = 100
MAX_SEATS_PER_ROW = 200
MAX_CAPACITY = 10_000
MAX_PRICE_CENTS = 100_000_000  # 1 000 000 MAD

COVER_PRESETS = {
    "Concert": "/static/covers/concert.svg",
    "Sport": "/static/covers/sport.svg",
    "Match": "/static/covers/sport.svg",
    "Théâtre": "/static/covers/theatre.svg",
    "Spectacle": "/static/covers/theatre.svg",
    "Festival": "/static/covers/festival.svg",
    "Conférence": "/static/covers/conference.svg",
    "Autre": "/static/covers/autre.svg",
    "Test": "/static/covers/autre.svg",
}

LEGACY_METADATA = {
    "concert": {
        "city": "Casablanca",
        "venue": "Arena de Casablanca",
        "description": "Une soirée live exceptionnelle mêlant sonorités modernes et classiques sous un show lumineux immersif.",
    },
    "match": {
        "city": "Rabat",
        "venue": "Stade Atlas",
        "description": "Un choc sportif électrique en tribune et virage. Réservez votre siège en temps réel sans risque de survente.",
    },
    "spectacle": {
        "city": "Marrakech",
        "venue": "Théâtre des Arts",
        "description": "Une mise en scène contemporaine élégante et captivante dans une salle acoustique d'exception.",
    },
}

IMAGE_SIGNATURES = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
}


class EventServiceError(Exception):
    """Erreur métier avec code machine, message français et statut HTTP."""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


def utc_now():
    return datetime.now(timezone.utc)


def slugify(text, fallback="event"):
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    return (slug[:32].strip("-") or fallback)


def normalize_section_code(name):
    if not isinstance(name, str):
        raise EventServiceError("INVALID_SECTION", "Le nom de chaque section doit être une chaîne.")
    cleaned = unicodedata.normalize("NFKD", name.strip()).encode("ascii", "ignore").decode("ascii").upper()
    cleaned = re.sub(r"[^A-Z0-9]+", "_", cleaned).strip("_")
    if not cleaned or len(cleaned) > 24:
        raise EventServiceError(
            "INVALID_SECTION",
            f"Nom de section invalide ({name!r}). Utilisez 1 à 24 caractères alphanumériques.",
        )
    return cleaned


def clean_text(value, field_label, min_len=0, max_len=200):
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise EventServiceError("INVALID_INPUT", f"Le champ « {field_label} » doit être un texte.")
    if len(text) < min_len:
        raise EventServiceError("INVALID_INPUT", f"Le champ « {field_label} » est obligatoire.")
    if len(text) > max_len:
        raise EventServiceError("INVALID_INPUT", f"Le champ « {field_label} » dépasse {max_len} caractères.")
    return text


def parse_positive_int(value, field_label, min_val=1, max_val=10_000):
    if isinstance(value, bool):
        raise EventServiceError("INVALID_INPUT", f"Le champ « {field_label} » doit être un nombre entier.")
    try:
        parsed = int(str(value).strip())
    except (ValueError, TypeError):
        raise EventServiceError("INVALID_INPUT", f"Le champ « {field_label} » doit être un nombre entier.")
    if parsed < min_val or parsed > max_val:
        raise EventServiceError(
            "INVALID_INPUT",
            f"Le champ « {field_label} » doit être compris entre {min_val} et {max_val}.",
        )
    return parsed


def parse_price_cents(value, is_mad=False, field_label="Prix"):
    if value is None or isinstance(value, bool):
        raise EventServiceError("INVALID_PRICE", f"{field_label} manquant ou invalide.")
    if is_mad:
        raw = str(value).strip().replace(",", ".")
        try:
            dec = Decimal(raw)
        except (InvalidOperation, ValueError):
            raise EventServiceError("INVALID_PRICE", f"{field_label} en MAD invalide.")
        if not dec.is_finite() or dec <= 0:
            raise EventServiceError("INVALID_PRICE", f"{field_label} doit être strictement positif.")
        cents_dec = dec * Decimal("100")
        if cents_dec != cents_dec.to_integral_value():
            raise EventServiceError("INVALID_PRICE", f"{field_label} accepte au maximum 2 décimales.")
        cents = int(cents_dec)
    else:
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise EventServiceError("INVALID_PRICE", f"{field_label} en centimes doit être un entier.")
            cents = int(value)
        else:
            try:
                cents = int(str(value).strip())
            except (ValueError, TypeError):
                raise EventServiceError("INVALID_PRICE", f"{field_label} en centimes invalide.")
    if cents <= 0 or cents > MAX_PRICE_CENTS:
        raise EventServiceError(
            "INVALID_PRICE",
            f"{field_label} doit être compris entre 0,01 MAD et {MAX_PRICE_CENTS // 100:,} MAD.".replace(",", " "),
        )
    return cents


def validate_datetime_str(value):
    text = clean_text(value, "Date et heure", min_len=10, max_len=32)
    normalized = text.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(normalized, fmt)
            return dt.strftime("%Y-%m-%d %H:%M") if fmt != "%Y-%m-%d" else dt.strftime("%Y-%m-%d 20:00")
        except ValueError:
            continue
    raise EventServiceError(
        "INVALID_DATE",
        "Format de date et heure invalide. Utilisez le format AAAA-MM-JJ HH:MM.",
    )


def validate_cover_image(value):
    text = clean_text(value, "Image de couverture", min_len=0, max_len=500)
    if not text:
        return ""
    if text.startswith("/static/"):
        if ".." in text or "\\" in text:
            raise EventServiceError("INVALID_IMAGE", "Chemin d'image de couverture invalide.")
        return text
    if re.match(r"^https?://[^\s<>\"']+$", text, re.IGNORECASE):
        return text
    raise EventServiceError(
        "INVALID_IMAGE",
        "L'image de couverture doit être une URL http(s) valide ou un fichier importé.",
    )


def save_cover_upload(file_storage):
    if file_storage is None or not file_storage.filename:
        raise EventServiceError("INVALID_IMAGE", "Aucun fichier sélectionné.")
    ext = Path(file_storage.filename).suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        raise EventServiceError(
            "INVALID_IMAGE",
            "Format non pris en charge. Utilisez PNG, JPG, WEBP ou GIF.",
        )
    raw = file_storage.read(MAX_UPLOAD_BYTES + 1)
    if not raw:
        raise EventServiceError("INVALID_IMAGE", "Le fichier image est vide.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise EventServiceError("INVALID_IMAGE", "L'image dépasse la taille maximale de 4 Mo.")
    if ext == ".webp":
        valid = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    else:
        valid = any(raw.startswith(sig) for sig in IMAGE_SIGNATURES[ext])
    if not valid:
        raise EventServiceError("INVALID_IMAGE", "Le contenu du fichier ne correspond pas à une image valide.")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"cover-{uuid4().hex}{ext}"
    (UPLOAD_DIR / filename).write_bytes(raw)
    return f"/static/uploads/{filename}"


def default_cover(kind):
    return COVER_PRESETS.get(kind, "/static/covers/autre.svg")


def generate_unique_id(name, collection):
    base = slugify(name, "item")
    for _ in range(10):
        candidate = f"{base}-{uuid4().hex[:8]}"
        if collection.find_one({"_id": candidate}, {"_id": 1}) is None:
            return candidate
    return f"{base}-{uuid4().hex}"


def build_room_sections(raw_sections, require_prices=True):
    if not isinstance(raw_sections, list) or len(raw_sections) == 0:
        raise EventServiceError("INVALID_SECTIONS", "Ajoutez au moins une section.")
    if len(raw_sections) > MAX_SECTIONS:
        raise EventServiceError("INVALID_SECTIONS", f"Maximum {MAX_SECTIONS} sections autorisées.")
    seen = set()
    section_names = []
    seats = []
    tariffs = {}
    section_defs = []
    for idx, item in enumerate(raw_sections, start=1):
        if not isinstance(item, dict):
            raise EventServiceError("INVALID_SECTIONS", f"Section #{idx} invalide.")
        code = normalize_section_code(item.get("name"))
        if code in seen:
            raise EventServiceError("DUPLICATE_SECTION", f"La section « {code} » est définie en double.")
        seen.add(code)
        rows = parse_positive_int(item.get("rows"), f"Rangées ({code})", 1, MAX_ROWS)
        per_row = parse_positive_int(
            item.get("seats_per_row"), f"Places par rangée ({code})", 1, MAX_SEATS_PER_ROW
        )
        if len(seats) + rows * per_row > MAX_CAPACITY:
            raise EventServiceError(
                "CAPACITY_EXCEEDED",
                f"La capacité totale ne doit pas dépasser {MAX_CAPACITY:,} places.".replace(",", " "),
            )
        price_cents = None
        if require_prices:
            if "price_cents" in item and item["price_cents"] not in (None, ""):
                price_cents = parse_price_cents(item["price_cents"], is_mad=False, field_label=f"Prix ({code})")
            elif "price_mad" in item and item["price_mad"] not in (None, ""):
                price_cents = parse_price_cents(item["price_mad"], is_mad=True, field_label=f"Prix ({code})")
            else:
                raise EventServiceError("INVALID_PRICE", f"Définissez un prix valide pour la section {code}.")
            tariffs[code] = price_cents
        section_names.append(code)
        section_defs.append({
            "name": code, "rows": rows, "seats_per_row": per_row, "capacity": rows * per_row,
        })
        for row in range(1, rows + 1):
            for number in range(1, per_row + 1):
                seats.append({
                    "id": f"{code}-{row:02}-{number:02}",
                    "section": code,
                    "row": row,
                    "number": number,
                })
    return section_names, seats, tariffs, section_defs


def build_room_document(room_name, raw_sections, city="", venue="", require_prices=True):
    name = clean_text(room_name, "Nom de la salle", min_len=2, max_len=120)
    section_names, seats, tariffs, section_defs = build_room_sections(raw_sections, require_prices=require_prices)
    room_id = generate_unique_id(name, db.rooms)
    room_doc = {
        "_id": room_id,
        "name": name,
        "sections": section_names,
        "seats": seats,
        "capacity": len(seats),
        "city": city,
        "venue": venue,
        "layout": section_defs,
        "created_at": utc_now().isoformat(),
    }
    return room_doc, tariffs


def create_room(payload):
    room_name = payload.get("name") or payload.get("room_name")
    city = clean_text(payload.get("city"), "Ville", 0, 80)
    venue = clean_text(payload.get("venue"), "Lieu", 0, 120)
    room_doc, _ = build_room_document(room_name, payload.get("sections"), city=city, venue=venue, require_prices=False)
    db.rooms.insert_one(room_doc)
    return room_doc


def room_summary(room_doc, events_count=0):
    layout = room_doc.get("layout")
    if not layout:
        counts = {}
        rows_by_section = {}
        max_num_by_section = {}
        for seat in room_doc.get("seats", []):
            sec = seat["section"]
            counts[sec] = counts.get(sec, 0) + 1
            rows_by_section[sec] = max(rows_by_section.get(sec, 0), seat["row"])
            max_num_by_section[sec] = max(max_num_by_section.get(sec, 0), seat["number"])
        layout = [
            {
                "name": sec,
                "rows": rows_by_section.get(sec, 0),
                "seats_per_row": max_num_by_section.get(sec, 0),
                "capacity": counts.get(sec, 0),
            }
            for sec in room_doc.get("sections", [])
        ]
    return {
        "_id": room_doc["_id"],
        "name": room_doc["name"],
        "capacity": room_doc["capacity"],
        "sections": room_doc.get("sections", []),
        "city": room_doc.get("city", ""),
        "venue": room_doc.get("venue", ""),
        "layout": layout,
        "events_count": events_count,
    }


def list_rooms():
    counts = {
        row["_id"]: row["n"]
        for row in db.events.aggregate([{"$group": {"_id": "$room_id", "n": {"$sum": 1}}}])
    }
    rooms = list(db.rooms.find({}, {"seats": 0}).sort("name", 1))
    # Récupère le layout uniquement si absent afin d'éviter de charger toutes les places inutilement.
    result = []
    for r in rooms:
        if "layout" not in r:
            full = db.rooms.find_one({"_id": r["_id"]})
            result.append(room_summary(full, counts.get(r["_id"], 0)))
        else:
            result.append(room_summary(r, counts.get(r["_id"], 0)))
    return result


def parse_tariffs_for_room(room_doc, raw_tariffs, is_mad=False):
    if not isinstance(raw_tariffs, dict):
        raise EventServiceError("INVALID_TARIFFS", "Les tarifs par section sont requis.")
    tariffs = {}
    for section in room_doc["sections"]:
        if section not in raw_tariffs or raw_tariffs[section] in (None, ""):
            raise EventServiceError("INVALID_TARIFFS", f"Tarif manquant pour la section « {section} ».")
        tariffs[section] = parse_price_cents(
            raw_tariffs[section], is_mad=is_mad, field_label=f"Prix ({section})"
        )
    return tariffs


def create_event_with_inventory(payload):
    """Crée un événement (et optionnellement sa salle), puis initialise Redis.

    En cas d'échec partiel entre MongoDB et Redis, l'événement ne reste jamais
    ouvert à la vente et les ressources nouvellement créées sont nettoyées.
    """
    if not isinstance(payload, dict):
        raise EventServiceError("INVALID_INPUT", "Corps JSON invalide.")

    name = clean_text(payload.get("name"), "Nom de l'événement", min_len=2, max_len=140)
    description = clean_text(payload.get("description"), "Description", min_len=0, max_len=1500)
    kind = clean_text(payload.get("kind"), "Catégorie", min_len=2, max_len=40)
    if kind not in ALLOWED_CATEGORIES:
        raise EventServiceError(
            "INVALID_CATEGORY",
            f"Catégorie invalide. Choisissez parmi : {', '.join(ALLOWED_CATEGORIES)}.",
        )
    date_str = validate_datetime_str(payload.get("date"))
    city = clean_text(payload.get("city"), "Ville", min_len=2, max_len=80)
    venue = clean_text(payload.get("venue"), "Lieu", min_len=0, max_len=120)
    cover_image = validate_cover_image(payload.get("cover_image")) or default_cover(kind)

    room_mode = payload.get("room_mode") or ("new" if payload.get("new_room") else "existing")
    if room_mode not in ("existing", "new"):
        raise EventServiceError("INVALID_ROOM", "Mode de salle invalide.")

    # Vérifier que MongoDB et Redis répondent avant toute écriture.
    try:
        db.command("ping")
        redis.ping()
    except (PyMongoError, RedisError) as exc:
        raise EventServiceError(
            "DATABASE_UNAVAILABLE",
            "MongoDB ou Redis est momentanément indisponible. Aucun événement créé.",
            status=503,
        ) from exc

    created_room_id = None
    if room_mode == "new":
        new_room = payload.get("new_room") if isinstance(payload.get("new_room"), dict) else {}
        room_name = new_room.get("name") or payload.get("room_name")
        sections = new_room.get("sections") or payload.get("sections")
        room_doc, tariffs = build_room_document(
            room_name, sections, city=city, venue=venue or clean_text(room_name, "Nom de la salle", 0, 120),
            require_prices=True,
        )
        if not venue:
            venue = room_doc["name"]
    else:
        room_id = clean_text(payload.get("room_id"), "Salle", min_len=1, max_len=80)
        room_doc = db.rooms.find_one({"_id": room_id})
        if room_doc is None:
            raise EventServiceError("ROOM_NOT_FOUND", "La salle sélectionnée est introuvable.", status=404)
        if "tariffs_mad" in payload and isinstance(payload["tariffs_mad"], dict):
            tariffs = parse_tariffs_for_room(room_doc, payload["tariffs_mad"], is_mad=True)
        else:
            tariffs = parse_tariffs_for_room(room_doc, payload.get("tariffs"), is_mad=False)
        if not venue:
            venue = room_doc.get("venue") or room_doc["name"]

    event_id = generate_unique_id(name, db.events)
    now_iso = utc_now().isoformat()
    event_doc = {
        "_id": event_id,
        "name": name,
        "description": description,
        "kind": kind,
        "date": date_str,
        "city": city,
        "venue": venue,
        "cover_image": cover_image,
        "room_id": room_doc["_id"],
        "capacity": room_doc["capacity"],
        "tariffs": tariffs,
        "test_only": False,
        "status": "initializing",
        "inventory_initialized": False,
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    # 1) Enregistrer la nouvelle salle si nécessaire.
    if room_mode == "new":
        try:
            db.rooms.insert_one(room_doc)
            created_room_id = room_doc["_id"]
        except PyMongoError as exc:
            raise EventServiceError(
                "DATABASE_ERROR",
                "Impossible d'enregistrer la nouvelle salle dans MongoDB.",
                status=503,
            ) from exc

    # 2) Enregistrer l'événement comme non initialisé (invisible du catalogue public).
    try:
        db.events.insert_one(event_doc)
    except PyMongoError as exc:
        if created_room_id:
            try:
                db.rooms.delete_one({"_id": created_room_id})
            except PyMongoError:
                pass
        raise EventServiceError(
            "DATABASE_ERROR",
            "Impossible d'enregistrer l'événement dans MongoDB.",
            status=503,
        ) from exc

    # 3) Garde anti-réinitialisation + initialisation atomique Redis via inventory.initialize().
    seats_payload = [{"id": s["id"], "price": tariffs[s["section"]]} for s in room_doc["seats"]]
    try:
        if inventory.is_ready(event_id) or db.tickets.count_documents({"event_id": event_id}):
            raise EventServiceError(
                "ALREADY_INITIALIZED",
                "Cet événement possède déjà un inventaire actif.",
                status=409,
            )
        init_res = inventory.initialize(event_id, seats_payload)
        if not init_res.get("ok"):
            code = init_res.get("code", "INIT_FAILED")
            if code != "PARTIAL_INVENTORY":
                try:
                    inventory.delete_event_keys(event_id)
                except RedisError:
                    pass
            db.events.delete_one({"_id": event_id})
            if created_room_id:
                db.rooms.delete_one({"_id": created_room_id})
            raise EventServiceError(
                code,
                "Initialisation Redis refusée : l'événement n'a pas été ouvert à la vente.",
                status=503,
            )
    except EventServiceError:
        raise
    except (RedisError, PyMongoError) as exc:
        # Nettoyer les écritures partielles ; si Redis ne répond pas, marquer init_failed.
        cleaned_redis = False
        try:
            inventory.delete_event_keys(event_id)
            cleaned_redis = True
        except RedisError:
            pass
        if cleaned_redis:
            try:
                db.events.delete_one({"_id": event_id})
                if created_room_id:
                    db.rooms.delete_one({"_id": created_room_id})
            except PyMongoError:
                pass
        else:
            try:
                db.events.update_one(
                    {"_id": event_id},
                    {"$set": {"status": "init_failed", "inventory_initialized": False, "updated_at": utc_now().isoformat()}},
                )
            except PyMongoError:
                pass
        raise EventServiceError(
            "REDIS_INIT_FAILED",
            "Échec d'initialisation de l'inventaire Redis. L'événement n'est pas publié.",
            status=503,
        ) from exc

    # 4) Rendre l'événement visible uniquement après confirmation de l'init Redis.
    try:
        db.events.update_one(
            {"_id": event_id},
            {"$set": {"inventory_initialized": True, "status": "active", "updated_at": utc_now().isoformat()}},
        )
    except PyMongoError as exc:
        # Rollback de l'inventaire Redis tout juste créé (aucun client ne connaît cet ID).
        try:
            inventory.delete_event_keys(event_id)
        except RedisError:
            pass
        raise EventServiceError(
            "PUBLISH_FAILED",
            "Échec lors de la publication finale dans MongoDB. L'inventaire Redis a été annulé.",
            status=503,
        ) from exc

    event_doc["inventory_initialized"] = True
    event_doc["status"] = "active"
    return {
        "event": enrich_event(event_doc, room_doc=room_doc, redis_info=inventory.summary(event_id)),
        "room": room_summary(room_doc, events_count=1),
        "initialized_seats": init_res.get("capacity", len(seats_payload)),
    }


def get_event_activity(event_id):
    mongo_tickets = db.tickets.count_documents({"event_id": event_id})
    mongo_checked_in = db.tickets.count_documents({"event_id": event_id, "used": True})
    try:
        r_info = inventory.summary(event_id)
    except RedisError:
        r_info = {
            "ready": False, "remaining": 0, "held": 0, "sold": 0,
            "waiting": 0, "admitted": 0, "pending": 0, "redis_error": True,
        }
    has_sales_or_holds = (
        mongo_tickets > 0 or r_info["sold"] > 0 or r_info["held"] > 0 or r_info["pending"] > 0
    )
    has_any_activity = has_sales_or_holds or r_info["waiting"] > 0 or r_info["admitted"] > 0
    return {
        "mongo_tickets": mongo_tickets,
        "mongo_checked_in": mongo_checked_in,
        "redis": r_info,
        "has_sales_or_holds": has_sales_or_holds,
        "has_any_activity": has_any_activity,
        "can_delete": not has_any_activity and not r_info.get("redis_error"),
        "can_edit_tariffs": not has_sales_or_holds and r_info["ready"] and not r_info.get("redis_error"),
    }


def enrich_event(doc, room_doc=None, redis_info=None, ticket_stats=None):
    eid = doc["_id"]
    legacy = LEGACY_METADATA.get(eid, {})
    if room_doc is None:
        room_doc = db.rooms.find_one({"_id": doc["room_id"]}, {"name": 1, "city": 1, "venue": 1, "sections": 1})
    if redis_info is None:
        try:
            redis_info = inventory.summary(eid)
        except RedisError:
            redis_info = {
                "ready": False, "remaining": 0, "held": 0, "sold": 0,
                "waiting": 0, "admitted": 0, "pending": 0, "redis_error": True,
            }
    tariffs = doc.get("tariffs") or {}
    prices = list(tariffs.values())
    status = doc.get("status") or ("active" if doc.get("inventory_initialized") else "initializing")
    enriched = {
        "_id": eid,
        "name": doc["name"],
        "kind": doc.get("kind", "Autre"),
        "date": doc.get("date", ""),
        "room_id": doc["room_id"],
        "room_name": room_doc["name"] if room_doc else doc["room_id"],
        "capacity": doc.get("capacity", 0),
        "tariffs": tariffs,
        "min_price_cents": min(prices) if prices else 0,
        "max_price_cents": max(prices) if prices else 0,
        "city": doc.get("city") or (room_doc.get("city") if room_doc else "") or legacy.get("city", "Maroc"),
        "venue": doc.get("venue") or (room_doc.get("venue") if room_doc else "") or (room_doc["name"] if room_doc else legacy.get("venue", "")),
        "description": doc.get("description") or legacy.get("description", ""),
        "cover_image": doc.get("cover_image") or default_cover(doc.get("kind", "Autre")),
        "status": status,
        "test_only": bool(doc.get("test_only", False)),
        "inventory_initialized": bool(doc.get("inventory_initialized", False)),
        "available_count": redis_info["remaining"],
        "held_count": redis_info["held"],
        "sold_redis_count": redis_info["sold"],
        "waiting_count": redis_info["waiting"],
        "admitted_count": redis_info["admitted"],
        "pending_count": redis_info["pending"],
        "redis_ready": redis_info["ready"],
    }
    if ticket_stats is not None:
        sold = ticket_stats.get("sold", 0)
        cap = enriched["capacity"]
        enriched.update({
            "sold_count": sold,
            "revenue_cents": ticket_stats.get("revenue_cents", 0),
            "checked_in_count": ticket_stats.get("checked_in", 0),
            "occupancy_pct": round((sold / cap) * 100, 2) if cap > 0 else 0,
        })
    return enriched


def list_public_events(query="", kind="", city="", date_filter="", include_closed=False):
    mongo_filter = {"test_only": False}
    if not include_closed:
        mongo_filter["inventory_initialized"] = True
        mongo_filter["status"] = {"$nin": list(CLOSED_STATUSES)}
    docs = list(db.events.find(mongo_filter).sort("date", 1))
    room_ids = list({d["room_id"] for d in docs})
    rooms_map = {
        r["_id"]: r
        for r in db.rooms.find({"_id": {"$in": room_ids}}, {"name": 1, "city": 1, "venue": 1, "sections": 1})
    }
    items = [enrich_event(d, room_doc=rooms_map.get(d["room_id"])) for d in docs]

    # Filtrage léger après enrichissement pour couvrir aussi les métadonnées des événements existants.
    q = (query or "").strip().lower()
    k = (kind or "").strip().lower()
    c = (city or "").strip().lower()
    d_filter = (date_filter or "").strip()

    def kind_matches(item_kind):
        ik = item_kind.lower()
        if ik == k:
            return True
        if k == "sport" and ik == "match":
            return True
        if k == "théâtre" and ik == "spectacle":
            return True
        return False

    filtered = []
    for item in items:
        if q:
            haystack = " ".join([
                item["name"], item["kind"], item["city"], item["venue"], item["room_name"], item["description"],
            ]).lower()
            if q not in haystack:
                continue
        if k and not kind_matches(item["kind"]):
            continue
        if c and item["city"].lower() != c:
            continue
        if d_filter:
            if not item["date"].startswith(d_filter):
                continue
        filtered.append(item)
    return filtered


def update_event(event_id, payload):
    doc = db.events.find_one({"_id": event_id})
    if doc is None:
        raise EventServiceError("EVENT_NOT_FOUND", "Événement introuvable.", status=404)
    if not isinstance(payload, dict):
        raise EventServiceError("INVALID_INPUT", "Corps JSON invalide.")

    activity = get_event_activity(event_id)

    # Refuser toute modification structurelle de capacité ou de salle.
    if ("room_id" in payload and payload["room_id"] != doc["room_id"]) or (
        "capacity" in payload and int(payload["capacity"]) != doc["capacity"]
    ):
        raise EventServiceError(
            "STRUCTURAL_CHANGE_FORBIDDEN",
            "La capacité et le plan de salle ne peuvent pas être modifiés après création afin de préserver la cohérence des places et billets.",
            status=409,
        )

    updates = {}
    if "name" in payload:
        updates["name"] = clean_text(payload["name"], "Nom de l'événement", min_len=2, max_len=140)
    if "description" in payload:
        updates["description"] = clean_text(payload["description"], "Description", min_len=0, max_len=1500)
    if "kind" in payload:
        kind = clean_text(payload["kind"], "Catégorie", min_len=2, max_len=40)
        allowed_with_legacy = set(ALLOWED_CATEGORIES) | {"Match", "Spectacle", "Test"}
        if kind not in allowed_with_legacy:
            raise EventServiceError("INVALID_CATEGORY", "Catégorie invalide.")
        updates["kind"] = kind
    if "date" in payload:
        updates["date"] = validate_datetime_str(payload["date"])
    if "city" in payload:
        updates["city"] = clean_text(payload["city"], "Ville", min_len=2, max_len=80)
    if "venue" in payload:
        updates["venue"] = clean_text(payload["venue"], "Lieu", min_len=1, max_len=120)
    if "cover_image" in payload:
        cover = validate_cover_image(payload["cover_image"])
        updates["cover_image"] = cover or default_cover(updates.get("kind", doc.get("kind", "Autre")))

    # Gestion sécurisée des tarifs.
    if "tariffs" in payload or "tariffs_mad" in payload:
        room_doc = db.rooms.find_one({"_id": doc["room_id"]})
        if room_doc is None:
            raise EventServiceError("ROOM_NOT_FOUND", "Salle associée introuvable.", status=404)
        if "tariffs_mad" in payload and isinstance(payload["tariffs_mad"], dict):
            new_tariffs = parse_tariffs_for_room(room_doc, payload["tariffs_mad"], is_mad=True)
        else:
            new_tariffs = parse_tariffs_for_room(room_doc, payload.get("tariffs"), is_mad=False)

        if new_tariffs != doc.get("tariffs"):
            if not activity["can_edit_tariffs"]:
                raise EventServiceError(
                    "TARIFFS_LOCKED",
                    "Impossible de modifier les tarifs : des billets ou réservations existent déjà pour cet événement.",
                    status=409,
                )
            seats_payload = [{"id": s["id"], "price": new_tariffs[s["section"]]} for s in room_doc["seats"]]
            res = inventory.update_prices(event_id, seats_payload)
            if not res.get("ok"):
                raise EventServiceError(
                    res.get("code", "TARIFFS_LOCKED"),
                    "Mise à jour des tarifs refusée par Redis (réservations ou ventes actives).",
                    status=409,
                )
            updates["tariffs"] = new_tariffs

    if updates:
        updates["updated_at"] = utc_now().isoformat()
        db.events.update_one({"_id": event_id}, {"$set": updates})
        doc.update(updates)

    return enrich_event(doc)


def change_event_status(event_id, new_status):
    if new_status not in ALLOWED_STATUSES:
        raise EventServiceError(
            "INVALID_STATUS",
            "Statut invalide. Utilisez active, closed ou archived.",
        )
    doc = db.events.find_one({"_id": event_id})
    if doc is None:
        raise EventServiceError("EVENT_NOT_FOUND", "Événement introuvable.", status=404)
    if new_status == "active":
        if not doc.get("inventory_initialized") or not inventory.is_ready(event_id):
            raise EventServiceError(
                "NOT_READY",
                "Impossible d'ouvrir cet événement : son inventaire Redis n'est pas initialisé.",
                status=409,
            )
    db.events.update_one(
        {"_id": event_id},
        {"$set": {"status": new_status, "updated_at": utc_now().isoformat()}},
    )
    doc["status"] = new_status
    return enrich_event(doc)


def delete_event(event_id):
    doc = db.events.find_one({"_id": event_id})
    if doc is None:
        raise EventServiceError("EVENT_NOT_FOUND", "Événement introuvable.", status=404)
    activity = get_event_activity(event_id)
    if activity["redis"].get("redis_error"):
        raise EventServiceError(
            "REDIS_UNAVAILABLE",
            "Impossible de vérifier les réservations Redis actives. Suppression annulée.",
            status=503,
        )
    if activity["has_any_activity"]:
        raise EventServiceError(
            "EVENT_HAS_ACTIVITY",
            "Suppression impossible : cet événement possède déjà des billets, réservations ou personnes en file d'attente. Fermez-le ou archivez-le plutôt.",
            status=409,
            details=activity,
        )
    inventory.delete_event_keys(event_id)
    db.events.delete_one({"_id": event_id})
    return {"deleted": True, "event_id": event_id, "name": doc["name"]}


def get_event_detailed_stats(event_id):
    doc = db.events.find_one({"_id": event_id})
    if doc is None:
        raise EventServiceError("EVENT_NOT_FOUND", "Événement introuvable.", status=404)
    room_doc = db.rooms.find_one({"_id": doc["room_id"]})
    activity = get_event_activity(event_id)
    ticket_agg = list(db.tickets.aggregate([
        {"$match": {"event_id": event_id}},
        {"$group": {
            "_id": None,
            "sold": {"$sum": 1},
            "revenue_cents": {"$sum": "$price_cents"},
            "checked_in": {"$sum": {"$cond": [{"$eq": ["$used", True]}, 1, 0]}},
        }},
    ]))
    stats_summary = ticket_agg[0] if ticket_agg else {"sold": 0, "revenue_cents": 0, "checked_in": 0}
    sections_sold = {row["section"]: row for row in event_section_stats(event_id)}
    section_counts = {}
    for seat in (room_doc.get("seats", []) if room_doc else []):
        sec = seat["section"]
        section_counts[sec] = section_counts.get(sec, 0) + 1
    breakdown = []
    for sec in (room_doc.get("sections", []) if room_doc else list(doc.get("tariffs", {}).keys())):
        srow = sections_sold.get(sec, {})
        cap = section_counts.get(sec, 0)
        sold = srow.get("sold", 0)
        breakdown.append({
            "section": sec,
            "capacity": cap,
            "price_cents": doc.get("tariffs", {}).get(sec, 0),
            "sold": sold,
            "revenue_cents": srow.get("revenue_cents", 0),
            "checked_in": srow.get("checked_in", 0),
            "occupancy_pct": round((sold / cap) * 100, 2) if cap > 0 else 0,
        })
    event_info = enrich_event(doc, room_doc=room_doc, redis_info=activity["redis"], ticket_stats=stats_summary)
    return {
        "event": event_info,
        "room": room_summary(room_doc) if room_doc else None,
        "activity": activity,
        "sections": breakdown,
    }


def admin_dashboard_data(include_test=True):
    mongo_filter = {} if include_test else {"test_only": {"$ne": True}}
    docs = list(db.events.find(mongo_filter).sort("date", 1))
    room_ids = list({d["room_id"] for d in docs})
    rooms_map = {
        r["_id"]: r
        for r in db.rooms.find({"_id": {"$in": room_ids}}, {"name": 1, "city": 1, "venue": 1, "sections": 1})
    }
    stats_rows = {
        row["_id"]: row
        for row in db.tickets.aggregate([
            {"$group": {
                "_id": "$event_id",
                "sold": {"$sum": 1},
                "revenue_cents": {"$sum": "$price_cents"},
                "checked_in": {"$sum": {"$cond": [{"$eq": ["$used", True]}, 1, 0]}},
            }}
        ])
    }

    events_out = []
    totals = {
        "total_events": 0,
        "public_events": 0,
        "active_events": 0,
        "closed_events": 0,
        "archived_events": 0,
        "capacity": 0,
        "sold_tickets": 0,
        "available_seats": 0,
        "held_reservations": 0,
        "revenue_cents": 0,
        "waiting_people": 0,
        "admitted_people": 0,
        "checked_in": 0,
        "pending_outbox": 0,
    }

    for doc in docs:
        eid = doc["_id"]
        t_stat = stats_rows.get(eid, {"sold": 0, "revenue_cents": 0, "checked_in": 0})
        item = enrich_event(doc, room_doc=rooms_map.get(doc["room_id"]), ticket_stats=t_stat)
        item["can_delete"] = (
            t_stat["sold"] == 0
            and item["sold_redis_count"] == 0
            and item["held_count"] == 0
            and item["waiting_count"] == 0
            and item["admitted_count"] == 0
            and item["pending_count"] == 0
        )
        item["can_edit_tariffs"] = (
            t_stat["sold"] == 0
            and item["sold_redis_count"] == 0
            and item["held_count"] == 0
            and item["pending_count"] == 0
            and item["redis_ready"]
        )
        events_out.append(item)

        # Comptabiliser les KPIs sur les événements publics (hors événement de test de charge).
        if not item["test_only"]:
            totals["total_events"] += 1
            totals["public_events"] += 1
            if item["status"] == "active":
                totals["active_events"] += 1
            elif item["status"] == "closed":
                totals["closed_events"] += 1
            elif item["status"] == "archived":
                totals["archived_events"] += 1
            totals["capacity"] += item["capacity"]
            totals["sold_tickets"] += item["sold_count"]
            totals["available_seats"] += item["available_count"]
            totals["held_reservations"] += item["held_count"]
            totals["revenue_cents"] += item["revenue_cents"]
            totals["waiting_people"] += item["waiting_count"]
            totals["admitted_people"] += item["admitted_count"]
            totals["checked_in"] += item["checked_in_count"]
            totals["pending_outbox"] += item["pending_count"]

    totals["occupancy_pct"] = (
        round((totals["sold_tickets"] / totals["capacity"]) * 100, 2)
        if totals["capacity"] > 0 else 0
    )
    return {"kpis": totals, "events": events_out, "categories": list(ALLOWED_CATEGORIES)}
