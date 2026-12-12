"""Storage adapters. SqlStore wraps PostgreSQL (typed relational table); NoSqlStore wraps MongoDB
(nested documents). Both expose the same small interface so search and replication are store-agnostic.
"""
import re
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from pymongo import ASCENDING, MongoClient

from config import MONGO_DB, MONGO_URI, PG_PARAMS
from schema import FIELDS, FIELD_BY_NAME, SEARCHABLE_FIELDS, from_document, mongo_changes, to_document

TABLE = "transactions"
LOG_TABLE = "replication_log"
SHARED_TABLE = "shared_records"
COLUMNS = [f.column for f in FIELDS]


@dataclass
class Record:
    record_id: int
    version: int
    values: dict


@contextmanager
def pg_conn():
    """One short-lived connection per unit of work (safe for Flask's threaded server)."""
    conn = psycopg.connect(**PG_PARAMS)
    try:
        with conn.transaction():
            yield conn
    finally:
        conn.close()


def ensure_database():
    name = PG_PARAMS["dbname"]
    with psycopg.connect(**{**PG_PARAMS, "dbname": "postgres"}, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone() is None:
            conn.execute(f'CREATE DATABASE "{name}"')


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SqlStore:
    name = "sql"
    label = "SQL (PostgreSQL)"

    def create_schema(self, reset=False):
        with pg_conn() as conn:
            if reset:
                conn.execute(f"DROP TABLE IF EXISTS {TABLE}")
            cols = ", ".join(f"{f.column} {f.sql_type}" for f in FIELDS)
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {TABLE} ("
                f"record_id INTEGER PRIMARY KEY, version INTEGER NOT NULL DEFAULT 1, {cols})"
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_transaction_id ON {TABLE} (transaction_id)")

    def insert(self, records):
        cols = ["record_id", "version"] + COLUMNS
        stmt = f"INSERT INTO {TABLE} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
        params = [[r.record_id, r.version] + [r.values.get(f.name) for f in FIELDS] for r in records]
        with pg_conn() as conn, conn.cursor() as cur:
            cur.executemany(stmt, params)

    def count(self) -> int:
        with pg_conn() as conn:
            return conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]

    def _row_to_record(self, row) -> Record:
        return Record(row[0], row[1], {f.name: row[i + 2] for i, f in enumerate(FIELDS)})

    def get_many(self, ids) -> dict:
        ids = list(ids)
        if not ids:
            return {}
        cols = ", ".join(["record_id", "version"] + COLUMNS)
        with pg_conn() as conn:
            rows = conn.execute(f"SELECT {cols} FROM {TABLE} WHERE record_id = ANY(%s)", (ids,)).fetchall()
        return {r[0]: self._row_to_record(r) for r in rows}

    def all_records(self) -> dict:
        cols = ", ".join(["record_id", "version"] + COLUMNS)
        with pg_conn() as conn:
            rows = conn.execute(f"SELECT {cols} FROM {TABLE}").fetchall()
        return {r[0]: self._row_to_record(r) for r in rows}

    def all_ids(self) -> set:
        with pg_conn() as conn:
            return {r[0] for r in conn.execute(f"SELECT record_id FROM {TABLE}").fetchall()}

    def search_ids(self, query: str) -> list:
        if query:
            where = " OR ".join(f"{f.column} ILIKE %s" for f in SEARCHABLE_FIELDS)
            params = [f"%{_like_escape(query)}%"] * len(SEARCHABLE_FIELDS)
        else:
            where, params = "TRUE", []
        with pg_conn() as conn:
            rows = conn.execute(f"SELECT record_id FROM {TABLE} WHERE {where} ORDER BY record_id", params).fetchall()
        return [r[0] for r in rows]

    def update(self, record_id, expected_version, new_version, changes: dict) -> bool:
        """Optimistic write: only succeeds if the stored version still equals expected_version."""
        sets = ["version = %s"] + [f"{FIELD_BY_NAME[n].column} = %s" for n in changes]
        params = [new_version] + list(changes.values()) + [record_id, expected_version]
        with pg_conn() as conn:
            cur = conn.execute(f"UPDATE {TABLE} SET {', '.join(sets)} WHERE record_id = %s AND version = %s", params)
            return cur.rowcount == 1

    def apply_snapshot(self, record_id, version, values: dict) -> bool:
        """Replication apply: only overwrites if the stored copy is strictly older."""
        changes = {f.name: values.get(f.name) for f in FIELDS}
        sets = ["version = %s"] + [f"{f.column} = %s" for f in FIELDS]
        params = [version] + list(changes.values()) + [record_id, version]
        with pg_conn() as conn:
            cur = conn.execute(f"UPDATE {TABLE} SET {', '.join(sets)} WHERE record_id = %s AND version < %s", params)
            return cur.rowcount == 1


class NoSqlStore:
    name = "nosql"
    label = "NoSQL (MongoDB)"

    def __init__(self):
        self.client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
        self.col = self.client[MONGO_DB]["transactions"]

    def create_schema(self, reset=False):
        if reset:
            self.col.drop()
        self.col.create_index([("Transaction_ID", ASCENDING)])

    def insert(self, records):
        docs = [to_document(r.record_id, r.version, r.values) for r in records]
        for i in range(0, len(docs), 2000):
            self.col.insert_many(docs[i:i + 2000], ordered=False)

    def count(self) -> int:
        return self.col.count_documents({})

    def _doc_to_record(self, doc) -> Record:
        record_id, version, values = from_document(doc)
        return Record(record_id, version, values)

    def get_many(self, ids) -> dict:
        ids = list(ids)
        if not ids:
            return {}
        return {d["_id"]: self._doc_to_record(d) for d in self.col.find({"_id": {"$in": ids}})}

    def all_records(self) -> dict:
        return {d["_id"]: self._doc_to_record(d) for d in self.col.find({})}

    def all_ids(self) -> set:
        return {d["_id"] for d in self.col.find({}, {"_id": 1})}

    def search_ids(self, query: str) -> list:
        flt = {}
        if query:
            pattern = re.escape(query)
            flt = {"$or": [{f.path: {"$regex": pattern, "$options": "i"}} for f in SEARCHABLE_FIELDS]}
        return [d["_id"] for d in self.col.find(flt, {"_id": 1}).sort("_id", ASCENDING)]

    def update(self, record_id, expected_version, new_version, changes: dict) -> bool:
        res = self.col.update_one(
            {"_id": record_id, "version": expected_version},
            {"$set": {**mongo_changes(changes), "version": new_version}},
        )
        return res.matched_count == 1

    def apply_snapshot(self, record_id, version, values: dict) -> bool:
        res = self.col.update_one(
            {"_id": record_id, "version": {"$lt": version}},
            {"$set": {**mongo_changes(values), "version": version}},
        )
        return res.matched_count == 1


SQL = SqlStore()
NOSQL = NoSqlStore()
STORES = {SQL.name: SQL, NOSQL.name: NOSQL}


def init_schema(reset=False):
    ensure_database()
    SQL.create_schema(reset)
    NOSQL.create_schema(reset)
    with pg_conn() as conn:
        if reset:
            conn.execute(f"DROP TABLE IF EXISTS {LOG_TABLE}")
        conn.execute(
            f"""CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
                seq BIGSERIAL PRIMARY KEY,
                record_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                target TEXT NOT NULL,
                version INTEGER NOT NULL,
                payload JSONB NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                applied_at TIMESTAMPTZ)"""
        )
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{LOG_TABLE}_pending ON {LOG_TABLE} (status, seq)")
        if reset:
            conn.execute(f"DROP TABLE IF EXISTS {SHARED_TABLE}")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {SHARED_TABLE} (record_id INTEGER PRIMARY KEY)")


def shared_ids() -> set:
    """Record ids that exist in both databases. Read from PostgreSQL so it works even if MongoDB is down."""
    with pg_conn() as conn:
        return {r[0] for r in conn.execute(f"SELECT record_id FROM {SHARED_TABLE}").fetchall()}


def mark_shared(record_ids):
    with pg_conn() as conn, conn.cursor() as cur:
        cur.executemany(f"INSERT INTO {SHARED_TABLE} (record_id) VALUES (%s) ON CONFLICT DO NOTHING",
                        [(i,) for i in record_ids])
