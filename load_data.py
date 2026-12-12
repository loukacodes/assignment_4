"""Load the sales CSV and split it across the two databases.

Every CSV row gets a record_id (its 1-based line number, because Transaction_ID is not unique
in the file). A seeded shuffle then assigns each record to one of three groups of equal size:
    1/3  SQL only      -> PostgreSQL
    1/3  NoSQL only    -> MongoDB
    1/3  both          -> PostgreSQL and MongoDB (these are the replicated records)
"""
import argparse
import csv
import random
import sys

from config import DEFAULT_CSV, SPLIT_SEED
from schema import FIELDS, parse
from stores import NOSQL, SQL, Record, init_schema, mark_shared


def read_csv(path) -> list:
    records = []
    with open(path, newline="", encoding="utf-8") as fh:
        for line_no, row in enumerate(csv.DictReader(fh), start=1):
            values = {}
            try:
                for f in FIELDS:
                    values[f.name] = parse(f, row.get(f.name))
            except ValueError as exc:
                raise ValueError(f"CSV record {line_no}: {exc}") from exc
            records.append(Record(record_id=line_no, version=1, values=values))
    return records


def split(records, seed=SPLIT_SEED):
    order = list(range(len(records))) # builds a list of positions, [0, 1, 2, ..., 18044]
    random.Random(seed).shuffle(order) 
    third = len(records) // 3 # computes one third of the total. For 18,045 records, that's 6,015.
    sql_only = [records[i] for i in order[:third]] # positions 0 to 6,014
    nosql_only = [records[i] for i in order[third:2 * third]] # positions 6,015 to 12,029
    both = [records[i] for i in order[2 * third:]] # the rest, 12,030 to 18,044
    return sql_only, nosql_only, both


def load(csv_path, reset=False):
    init_schema(reset=reset)
    if not reset and (SQL.count() or NOSQL.count()):
        raise SystemExit("Databases already contain data. Re-run with --reset to reload from the CSV.")

    records = read_csv(csv_path)
    sql_only, nosql_only, both = split(records)
    print(f"Read {len(records)} records from {csv_path}")
    print(f"  SQL only: {len(sql_only)}   NoSQL only: {len(nosql_only)}   both: {len(both)}")

    SQL.insert(sql_only + both)
    NOSQL.insert(nosql_only + both)
    mark_shared(r.record_id for r in both)
    print(f"Inserted {len(sql_only) + len(both)} rows into SQL and {len(nosql_only) + len(both)} documents into NoSQL.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Load and split the sales CSV across SQL and NoSQL.")
    parser.add_argument("--csv", default=str(DEFAULT_CSV))
    parser.add_argument("--reset", action="store_true", help="drop existing tables/collections first")
    args = parser.parse_args(argv)
    load(args.csv, reset=args.reset)


if __name__ == "__main__":
    sys.exit(main())
