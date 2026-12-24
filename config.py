"""Connexions aux deux bases. Les variables Docker remplacent les défauts locaux."""
import os
from pathlib import Path
import secrets
from pymongo import MongoClient
from pymongo.write_concern import WriteConcern
from redis import Redis

mongo = MongoClient(os.getenv("MONGO_URI", "mongodb://localhost:27017"),
                    serverSelectionTimeoutMS=4000)
# Journalisation des écritures définitives ; notre MongoDB est autonome.
db = mongo.get_database(os.getenv("DB_NAME", "billetterie"),
                        write_concern=WriteConcern(w=1, j=True))
redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                       decode_responses=True, socket_timeout=5,
                       socket_connect_timeout=5)
HOLD_MS = int(os.getenv("HOLD_SECONDS", "120")) * 1000
ADMISSION_MS = 60_000
ADMISSION_LIMIT = 100
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://localhost:5000").rstrip("/")
STAFF_PIN = os.getenv("STAFF_PIN", "demo1234")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin1234")
SECRET_KEY = os.getenv("FLASK_SECRET_KEY") or os.getenv("SECRET_KEY") or secrets.token_hex(32)
UPLOAD_DIR = Path(__file__).parent / "static" / "uploads"
MAX_UPLOAD_BYTES = 4 * 1024 * 1024
if HOLD_MS <= 0:
    raise ValueError("HOLD_SECONDS doit être positif")
