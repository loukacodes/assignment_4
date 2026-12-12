"""Search across both databases, or one of them, and merge results by record_id."""
from schema import to_text_map
from stores import NOSQL, SQL

SCOPES = {
    "all": "All records",
    "sql": "SQL only",
    "nosql": "NoSQL only",
    "both": "In both databases",
}


def search_ids(query: str, scope: str) -> list:
    # "SQL only" / "NoSQL only" exclude records that also exist in the other database.
    if scope == SQL.name:
        other = NOSQL.all_ids()
        return [i for i in SQL.search_ids(query) if i not in other]
    if scope == NOSQL.name:
        other = SQL.all_ids()
        return [i for i in NOSQL.search_ids(query) if i not in other]
    if scope == "both":
        return sorted(set(SQL.search_ids(query)) & set(NOSQL.search_ids(query)))
    return sorted(set(SQL.search_ids(query)) | set(NOSQL.search_ids(query)))


def page_rows(ids: list, scope: str) -> list:
    """Return one display row per record id, showing where each copy lives."""
    sql_recs = SQL.get_many(ids)
    nosql_recs = NOSQL.get_many(ids)
    rows = []
    for rid in ids:
        s, n = sql_recs.get(rid), nosql_recs.get(rid)
        candidates = [n, s] if scope == NOSQL.name else [s, n]
        primary = next(c for c in candidates if c is not None)
        diverged = bool(s and n and (
            s.version != n.version or to_text_map(s.values) != to_text_map(n.values)
        ))
        rows.append({
            "record_id": rid,
            "version": primary.version,
            "data": primary.values,
            "in_sql": s is not None,
            "in_nosql": n is not None,
            "diverged": diverged,
        })
    return rows
