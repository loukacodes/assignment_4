"""Flask front end. Same look and layout as the assignment_2 dashboard (index.ejs), ported to Jinja."""
from math import ceil

from flask import Flask, abort, flash, redirect, render_template, request, url_for

from config import FLASK_SECRET, PAGE_SIZE
from replication import (
    NotFoundError,
    StaleRecordError,
    consistency_report,
    log_summary,
    other_store,
    replicate_pending,
    update_record,
)
from schema import EDITABLE_FIELDS, FIELDS, to_text, to_text_map
from search import SCOPES, page_rows, search_ids
from stores import STORES, shared_ids

app = Flask(__name__)
app.secret_key = FLASK_SECRET


def _input_type(field):
    return {"int": "number", "decimal": "number", "date": "date", "time": "time"}.get(field.kind, "text")


def _form_fields(values: dict, raw: dict | None):
    """Pairs of (field, text value, html input type) for the edit form."""
    out = []
    for f in FIELDS:
        if raw is not None and f.name in raw:
            text = raw[f.name]
        else:
            text = to_text(f, values.get(f.name)) or ""
        out.append({"field": f, "value": text, "input_type": _input_type(f)})
    return out


@app.get("/")
def search_page():
    query = request.args.get("q", "").strip()
    scope = request.args.get("scope", "all")
    if scope not in SCOPES:
        scope = "all"
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1

    try:
        ids = search_ids(query, scope)
        pages = max(1, ceil(len(ids) / PAGE_SIZE))
        page = min(page, pages)
        chunk = ids[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
        rows = page_rows(chunk, scope)
    except Exception as exc:  # a database is unreachable
        ids, rows, pages, page = [], [], 1, 1
        flash(f"Search unavailable: a database could not be reached ({exc.__class__.__name__}). "
              "Start the database and search again.", "error")
    return render_template(
        "search.html",
        query=query,
        scope=scope,
        scopes=SCOPES,
        rows=rows,
        total=len(ids),
        page=page,
        pages=pages,
        fields=FIELDS,
    )


@app.get("/record/<int:record_id>")
def record_page(record_id):
    store_name = request.args.get("store", "sql")
    if store_name not in STORES:
        abort(400)
    return _render_record(record_id, store_name)


def _render_record(record_id, store_name, raw=None, error=None, status=200):
    store = STORES[store_name]
    rec = store.get_many([record_id]).get(record_id)
    if rec is None:
        abort(404)
    replica, replica_error = None, None
    if record_id in shared_ids():
        try:
            replica = STORES[other_store(store_name)].get_many([record_id]).get(record_id)
        except Exception as exc:  # other database unreachable: show the record anyway
            replica_error = str(exc)
    diverged = bool(replica and (replica.version != rec.version or _differs(rec, replica)))
    return render_template(
        "record.html",
        record_id=record_id,
        store=store,
        store_name=store_name,
        version=rec.version,
        other=STORES[other_store(store_name)],
        replica=replica,
        diverged=diverged,
        replica_error=replica_error,
        shared=record_id in shared_ids(),
        form_fields=_form_fields(rec.values, raw),
        transaction_id=rec.values.get("Transaction_ID"),
        error=error,
    ), status


def _differs(a, b):
    return to_text_map(a.values) != to_text_map(b.values)


@app.post("/record/<int:record_id>/update")
def record_update(record_id):
    store_name = request.form.get("store", "")
    if store_name not in STORES:
        abort(400)
    try:
        expected = int(request.form.get("version", "0"))
    except ValueError:
        abort(400)
    raw = {f.name: request.form.get(f.name, "") for f in EDITABLE_FIELDS}

    try:
        result = update_record(record_id, store_name, expected, raw)
    except StaleRecordError as exc:
        flash(f"Not saved: {exc}. Reload the record and try again.", "error")
        return redirect(url_for("record_page", record_id=record_id, store=store_name))
    except NotFoundError as exc:
        abort(404, str(exc))
    except ValueError as exc:
        return _render_record(record_id, store_name, raw=raw, error=str(exc), status=400)
    except Exception as exc:  # a database is unreachable; nothing was queued
        flash(f"Not saved: {exc}", "error")
        return redirect(url_for("record_page", record_id=record_id, store=store_name))

    if result["unchanged"]:
        flash("No changes to save.", "info")
    else:
        msg = f"Saved to {STORES[store_name].label} as version {result['version']}."
        if result["queued"]:
            rep = result["replication"]
            summary = ", ".join(f"{k} {v}" for k, v in rep.items()) or "nothing to ship"
            msg += f" Replicated to {STORES[other_store(store_name)].label}: {summary}."
        else:
            msg += " This record has no copy in the other database, so nothing was replicated."
        flash(msg, "success")
    return redirect(url_for("record_page", record_id=record_id, store=store_name))


@app.get("/replication")
def replication_page():
    summary = log_summary()
    report = consistency_report() if request.args.get("check") else None
    return render_template("replication.html", summary=summary, report=report)


@app.post("/replication/run")
def replication_run():
    rep = replicate_pending()
    flash("Replication run: " + (", ".join(f"{k} {v}" for k, v in rep.items()) or "no pending entries"), "info")
    return redirect(url_for("replication_page"))


if __name__ == "__main__":
    app.run(port=5000, debug=False)
