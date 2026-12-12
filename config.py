"""Connection settings and tuning values. Every value can be overridden with an environment variable."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

PG_PARAMS = {
    "host": os.getenv("PG_HOST", "localhost"),
    "port": int(os.getenv("PG_PORT", "5432")),
    "dbname": os.getenv("PG_DB", "assignment_4"),
    "user": os.getenv("PG_USER", "postgres"),
    "password": os.getenv("PG_PASSWORD", "admin"),
}

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "assignment_4")

DEFAULT_CSV = BASE_DIR / "Sales_transactions_2022_2025 (1).csv"
SPLIT_SEED = 42                # fixed seed so the 1/3 split is reproducible
MAX_REPLICATION_ATTEMPTS = 5   # after this many failed deliveries an outbox entry is marked 'failed'
PAGE_SIZE = 25
FLASK_SECRET = os.getenv("FLASK_SECRET", "dev-only-change-me")
