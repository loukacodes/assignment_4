"""Replication protocol between the SQL (PostgreSQL) and NoSQL (MongoDB) copies.

Protocol (primary-copy, per-record versions, log shipping):
1. Write at the origin. The store the user edited is the origin. The update succeeds only if the
   origin's version still equals the version the user saw (optimistic concurrency), and bumps it by one.
2. Outbox. If the other store also holds the record, a full snapshot of the new state with the new
   version is appended to replication_log in PostgreSQL (status 'pending').
3. Ship. replicate_pending() runs after every write and on demand. For each pending entry, in order:
     - replica missing            -> 'skipped'
     - replica older              -> apply snapshot (guarded by version < new, so it is idempotent)  -> 'applied'
     - replica has same version   -> identical content: 'applied'; different content: 'conflict' (logged, nothing overwritten)
     - replica newer              -> 'superseded' (a later write already reached it)
   A delivery error stops the batch to keep ordering, increments attempts, and marks 'failed' after MAX attempts.
"""
from psycopg.types.json import Jsonb

from config import MAX_REPLICATION_ATTEMPTS
from schema import EDITABLE_FIELDS, from_text_map, parse, to_text_map
from stores import LOG_TABLE, NOSQL, SQL, STORES, pg_conn, shared_ids


class StaleRecordError(Exception):
    """The record changed since the user loaded it (or lost an optimistic-lock race)."""


class NotFoundError(Exception):
    pass


def other_store(name: str) -> str:
    return NOSQL.name if name == SQL.name else SQL.name


def parse_changes(current_values: dict, raw: dict, fields) -> dict:
    """Parse submitted form values and keep only the fields that really changed."""
    changes = {}
    for f in fields:
        if f.name not in raw:
            continue
        new_value = parse(f, raw[f.name])
        if new_value != current_values.get(f.name):
            changes[f.name] = new_value
    return changes


def update_record(record_id: int, origin_name: str, expected_version: int, raw: dict) -> dict:
    origin = STORES[origin_name]
    current = origin.get_many([record_id]).get(record_id)
    if current is None:
        raise NotFoundError(f"record {record_id} not found in {origin.label}")
    if current.version != expected_version:
        raise StaleRecordError(f"record was changed by someone else (now version {current.version})")

    changes = parse_changes(current.values, raw, EDITABLE_FIELDS)
    if not changes:
        return {"unchanged": True, "version": current.version, "queued": False, "replication": None}

    if "Order_Date" in changes:  # keep the derived Order_Year consistent with Order_Date
        d = changes["Order_Date"]
        changes["Order_Year"] = d.year if d else None

    new_version = expected_version + 1
    if not origin.update(record_id, expected_version, new_version, changes):
        raise StaleRecordError("record was changed by someone else while saving")

    new_values = {**current.values, **changes}
    replica = STORES[other_store(origin_name)]
    has_replica = record_id in shared_ids()
    if has_replica:
        with pg_conn() as conn:
            conn.execute(
                f"INSERT INTO {LOG_TABLE} (record_id, source, target, version, payload) VALUES (%s, %s, %s, %s, %s)",
                (record_id, origin_name, replica.name, new_version, Jsonb(to_text_map(new_values))),
            )
    summary = replicate_pending()
    return {"unchanged": False, "version": new_version, "queued": has_replica, "replication": summary}


def _apply(target, record_id: int, version: int, payload: dict) -> str:
    current = target.get_many([record_id]).get(record_id)
    if current is None:
        return "skipped"
    if current.version < version:
        return "applied" if target.apply_snapshot(record_id, version, from_text_map(payload)) else "superseded"
    if current.version == version:
        return "applied" if to_text_map(current.values) == payload else "conflict"
    return "superseded"


def replicate_pending(limit: int = 1000) -> dict:
    counts = {}
    with pg_conn() as conn:
        rows = conn.execute(
            f"SELECT seq, record_id, target, version, payload FROM {LOG_TABLE} "
            f"WHERE status = 'pending' ORDER BY seq LIMIT %s FOR UPDATE SKIP LOCKED",
            (limit,),
        ).fetchall()
        for seq, record_id, target_name, version, payload in rows:
            try:
                status = _apply(STORES[target_name], record_id, version, payload)
            except Exception as exc:  # target unreachable: stop here so later entries are not applied out of order
                conn.execute(
                    f"UPDATE {LOG_TABLE} SET attempts = attempts + 1, last_error = %s, "
                    f"status = CASE WHEN attempts + 1 >= %s THEN 'failed' ELSE 'pending' END WHERE seq = %s",
                    (str(exc)[:500], MAX_REPLICATION_ATTEMPTS, seq),
                )
                counts["error"] = counts.get("error", 0) + 1
                break
            conn.execute(
                f"UPDATE {LOG_TABLE} SET status = %s, last_error = NULL, applied_at = now() WHERE seq = %s",
                (status, seq),
            )
            counts[status] = counts.get(status, 0) + 1
    return counts


def log_summary(recent_limit: int = 50) -> dict:
    with pg_conn() as conn:
        by_status = dict(conn.execute(f"SELECT status, count(*) FROM {LOG_TABLE} GROUP BY status").fetchall())
        recent = conn.execute(
            f"SELECT seq, record_id, source, target, version, status, attempts, last_error, created_at, applied_at "
            f"FROM {LOG_TABLE} ORDER BY seq DESC LIMIT %s",
            (recent_limit,),
        ).fetchall()
    cols = ["seq", "record_id", "source", "target", "version", "status", "attempts", "last_error", "created_at", "applied_at"]
    return {"by_status": by_status, "recent": [dict(zip(cols, r)) for r in recent]}


def consistency_report() -> dict:
    sql_recs = SQL.all_records()
    nosql_recs = NOSQL.all_records()
    both_ids = set(sql_recs) & set(nosql_recs)
    diverged = sorted(
        i for i in both_ids
        if sql_recs[i].version != nosql_recs[i].version
        or to_text_map(sql_recs[i].values) != to_text_map(nosql_recs[i].values)
    )
    with pg_conn() as conn:
        pending = conn.execute(f"SELECT count(*) FROM {LOG_TABLE} WHERE status = 'pending'").fetchone()[0]
    return {
        "sql_total": len(sql_recs),
        "nosql_total": len(nosql_recs),
        "sql_only": len(set(sql_recs) - set(nosql_recs)),
        "nosql_only": len(set(nosql_recs) - set(sql_recs)),
        "both": len(both_ids),
        "in_sync": len(both_ids) - len(diverged),
        "diverged": len(diverged),
        "diverged_sample": diverged[:20],
        "pending": pending,
    }
