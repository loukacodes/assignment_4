"""Single source of truth for a sales transaction.

Each Field says how one CSV column is typed, which SQL column it maps to (lower-cased name)
and where it lives inside the MongoDB document (dotted path, so the document is nested).
"""
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from bson.decimal128 import Decimal128


@dataclass(frozen=True)
class Field:
    name: str                 # CSV header; the canonical field name used everywhere in Python
    kind: str                 # text | int | decimal | date | time
    path: str                 # dotted path inside the MongoDB document
    editable: bool = True
    searchable: bool = False
    scale: int = 2            # decimal places for decimal fields

    @property
    def column(self) -> str:
        return self.name.lower()

    @property
    def sql_type(self) -> str:
        return {
            "text": "TEXT",
            "int": "INTEGER",
            "decimal": f"NUMERIC(14,{self.scale})",
            "date": "DATE",
            "time": "TIME",
        }[self.kind]


FIELDS = [
    Field("Transaction_ID", "text", "Transaction_ID", editable=False, searchable=True),
    Field("Order_ID", "text", "Order_ID", searchable=True),
    Field("Customer_ID", "text", "customer.id", searchable=True),
    Field("Customer_Name", "text", "customer.name", searchable=True),
    Field("Customer_Age", "int", "customer.age"),
    Field("Customer_Gender", "text", "customer.gender"),
    Field("Customer_Segment", "text", "customer.segment"),
    Field("Order_Date", "date", "Order_Date"),
    Field("Order_Time", "time", "Order_Time"),
    Field("Sales_Channel", "text", "Sales_Channel"),
    Field("Store_ID", "text", "store.id"),
    Field("Store_Name", "text", "store.name", searchable=True),
    Field("Country", "text", "store.country", searchable=True),
    Field("Region", "text", "store.region"),
    Field("City", "text", "store.city", searchable=True),
    Field("Product_ID", "text", "product.id", searchable=True),
    Field("Product_Name", "text", "product.name", searchable=True),
    Field("Product_Category", "text", "product.category"),
    Field("Product_Subcategory", "text", "product.subcategory"),
    Field("Quantity", "int", "sale.quantity"),
    Field("Unit_Price", "decimal", "sale.unit_price"),
    Field("Discount_Percentage", "decimal", "sale.discount_percentage"),
    Field("Sales_Amount", "decimal", "sale.sales_amount"),
    Field("Cost_Amount", "decimal", "sale.cost_amount"),
    Field("Profit", "decimal", "sale.profit"),
    Field("Payment_Method", "text", "payment.method"),
    Field("Order_Status", "text", "fulfillment.status"),
    Field("Shipping_Method", "text", "fulfillment.shipping_method"),
    Field("Delivery_Days", "int", "fulfillment.delivery_days"),
    Field("Return_Flag", "text", "returns.flag"),
    Field("Return_Reason", "text", "returns.reason"),
    Field("Sales_Representative", "text", "Sales_Representative", searchable=True),
    Field("Promotion_Code", "text", "Promotion_Code", searchable=True),
    Field("Customer_Rating", "decimal", "Customer_Rating", scale=1),
    Field("Inventory_Level", "int", "inventory.level"),
    # Derived from Order_Date; recalculated on save, never typed by the user.
    Field("Order_Year", "int", "Order_Year", editable=False),
]

FIELD_BY_NAME = {f.name: f for f in FIELDS}
EDITABLE_FIELDS = [f for f in FIELDS if f.editable]
SEARCHABLE_FIELDS = [f for f in FIELDS if f.searchable]


# ---------- parsing (CSV / HTML form text -> Python value) ----------

def parse(field: Field, raw):
    """Convert raw text (or an already-typed value) into the Python type for this field. '' means NULL."""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if raw == "":
            return None
    try:
        if field.kind == "text":
            return str(raw)
        if field.kind == "int":
            d = Decimal(str(raw))
            if not d.is_finite() or d != d.to_integral_value():
                raise ValueError("must be a whole number")
            return int(d)
        if field.kind == "decimal":
            d = Decimal(str(raw))
            if not d.is_finite():
                raise ValueError("must be a finite number")
            return d.quantize(Decimal(1).scaleb(-field.scale), rounding=ROUND_HALF_UP)
        if field.kind == "date":
            return raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        if field.kind == "time":
            return raw if isinstance(raw, time) else time.fromisoformat(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field.name}: invalid {field.kind} value {raw!r}") from exc
    raise ValueError(f"unknown field kind {field.kind}")


# ---------- canonical text (used for replication payloads and equality checks) ----------

def to_text(field: Field, value):
    if value is None:
        return None
    if field.kind == "date":
        return value.isoformat()
    if field.kind == "time":
        return value.isoformat()
    if field.kind == "decimal":
        return f"{Decimal(value):.{field.scale}f}"
    return str(value)


def to_text_map(values: dict) -> dict:
    return {f.name: to_text(f, values.get(f.name)) for f in FIELDS}


def from_text_map(text_map: dict) -> dict:
    return {f.name: parse(f, text_map.get(f.name)) for f in FIELDS}


# ---------- MongoDB document mapping ----------

def _set_path(doc: dict, path: str, value):
    parts = path.split(".")
    cur = doc
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def _get_path(doc: dict, path: str):
    cur = doc
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def to_mongo(field: Field, value):
    if value is None:
        return None
    if field.kind == "date":
        return datetime(value.year, value.month, value.day)   # BSON has no pure date type
    if field.kind == "decimal":
        return Decimal128(value)
    if field.kind == "time":
        return value.isoformat()
    return value


def from_mongo(field: Field, raw):
    if raw is None:
        return None
    if field.kind == "date":
        return raw.date() if isinstance(raw, datetime) else raw
    if field.kind == "decimal":
        d = raw.to_decimal() if isinstance(raw, Decimal128) else Decimal(str(raw))
        return d.quantize(Decimal(1).scaleb(-field.scale), rounding=ROUND_HALF_UP)
    if field.kind == "time":
        return time.fromisoformat(raw) if isinstance(raw, str) else raw
    return raw


def to_document(record_id: int, version: int, values: dict) -> dict:
    doc = {"_id": record_id, "version": version}
    for f in FIELDS:
        _set_path(doc, f.path, to_mongo(f, values.get(f.name)))
    return doc


def from_document(doc: dict):
    values = {f.name: from_mongo(f, _get_path(doc, f.path)) for f in FIELDS}
    return doc["_id"], doc["version"], values


def mongo_changes(values: dict) -> dict:
    """Build a $set body with dotted paths for the given field values."""
    return {f.path: to_mongo(f, values[f.name]) for f in FIELDS if f.name in values}
