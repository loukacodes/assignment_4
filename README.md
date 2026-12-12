# Assignment 4: Sales Transactions across SQL and NoSQL

The 18,045 sales transactions from `Sales_transactions_2022_2025 (1).csv` are split across a relational
database (PostgreSQL) and a document database (MongoDB). A web UI (same layout as assignment_2) searches
and edits the data, and a replication protocol keeps the copies that exist in both databases in sync.

## Data distribution

Every CSV row gets a `record_id` (its line number). `Transaction_ID` is not unique in the file (45 values
repeat), so it cannot be the key. A seeded shuffle (seed 42) splits the records into three equal groups:

| Group      | Records | Stored in              |
| ---------- | ------- | ---------------------- |
| SQL only   | 6,015   | PostgreSQL             |
| NoSQL only | 6,015   | MongoDB                |
| Both       | 6,015   | PostgreSQL and MongoDB |

The split is deterministic, so re-running the loader gives the same groups.

## Data model

- **PostgreSQL** (`transactions` table): one typed column per field (`INTEGER`, `NUMERIC(14,2)`, `DATE`, `TIME`, `TEXT`), plus `record_id` (primary key) and `version`.
- **MongoDB** (`transactions` collection): one nested document per record, grouped by concern:
  `customer {id, name, age, gender, segment}`, `store {...}`, `product {...}`, `sale {quantity, unit_price, ...}`, `payment`, `fulfillment`, `returns`, `inventory`. Dates are BSON dates, money is `Decimal128`.
- `schema.py` is the single source of truth. Each field maps to a CSV column, an SQL column and a Mongo path, so both stores are always written the same way.

## Setup

Requirements: Python 3.10+, a running PostgreSQL (`assignment_4` database is created automatically), and a running MongoDB on `localhost:27017`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python assignment_4.py load --reset      # create tables/collections and load + split the CSV
python assignment_4.py serve             # open http://127.0.0.1:5000
```

Connection settings can be overridden with `PG_HOST`, `PG_PORT`, `PG_DB`, `PG_USER`, `PG_PASSWORD`, `MONGO_URI`, `MONGO_DB`.
