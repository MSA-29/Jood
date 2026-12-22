import os
from datetime import datetime

import numpy as np
import pandas as pd

from storage import excel_store
from storage.excel_store import (DATA_FILE, DATE_COLUMNS, ID_COLUMNS, NUMBER_COLUMNS,
                                 join_location, split_location, to_datetime_any, normalize_types)

TABLES = {
    "users": "user_id full_name user_role beneficiary_type phone email password_hash age governorate "
             "address_area latitude longitude created_at is_synthetic needs_review review_reason is_active",
    "donations": "donation_id donor_id donor_display_name category item_name food_type medicine_id "
                 "association_name medical_specialty season size description quantity unit available_quantity "
                 "donation_date expiration_date location_area location_governorate latitude longitude status "
                 "status_updated_at reviewed_by is_synthetic needs_review review_reason",
    "requests": "request_id request_group_id beneficiary_id category item_details food_type medicine_id season "
                "quantity unit urgency_level request_date location_area location_governorate latitude longitude "
                "status rejection_reason status_updated_at notes is_synthetic needs_review review_reason",
    "transactions": "transaction_id donation_id request_id category unit matched_qty status matched_by "
                    "matched_at delivered_at is_synthetic needs_review review_reason",
    "admins": "admin_id full_name email password_hash is_active",
    "audit_log": "log_id timestamp actor entity entity_id action field old_value new_value note",
    "medicines_catalog": "medicine_id medicine_name medical_specialty item_type default_unit requires_expiry",
}
KEYS = dict(ID_COLUMNS, medicines_catalog="medicine_id")
BOOLEAN_COLUMNS = {"is_synthetic", "needs_review", "is_active", "requires_expiry"}


def database_url():
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    try:
        import streamlit as st
        return st.secrets.get("DATABASE_URL")
    except Exception:
        return None


def using_database():
    return bool(database_url())


def column_kind(table, column):
    if column in DATE_COLUMNS.get(table, []):
        return "timestamp"
    if column in NUMBER_COLUMNS.get(table, []):
        return "double precision"
    if column in BOOLEAN_COLUMNS:
        return "boolean"
    return "text"


def connect():
    import psycopg
    return psycopg.connect(database_url(), prepare_threshold=None)


def convert(value, kind):
    if value is None or value is pd.NA or value is pd.NaT or (isinstance(value, float) and np.isnan(value)):
        return None
    if kind == "timestamp":
        return pd.Timestamp(value).to_pydatetime()
    if kind == "double precision":
        return float(value)
    if kind == "boolean":
        return str(value).strip().lower() in ("true", "1", "1.0", "yes")
    return str(value)


def create_schema(conn):
    from psycopg import sql
    with conn.cursor() as cur:
        for table, columns in TABLES.items():
            parts = []
            for column in columns.split():
                part = sql.SQL("{} {}").format(sql.Identifier(column), sql.SQL(column_kind(table, column)))
                if column == KEYS[table]:
                    part = sql.SQL("{} PRIMARY KEY").format(part)
                parts.append(part)
            cur.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
                sql.Identifier(table), sql.SQL(", ").join(parts)))
            # Closes Supabase's public Data API. The app uses the connection string, which is not affected.
            cur.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(sql.Identifier(table)))


def ensure_columns(cur, table, columns):
    from psycopg import sql
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s", (table,))
    existing = {row[0] for row in cur.fetchall()}
    for column in columns:
        if column not in existing:
            cur.execute(sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                sql.Identifier(table), sql.Identifier(column), sql.SQL(column_kind(table, column))))


def read_table(cur, table):
    from psycopg import sql
    cur.execute(sql.SQL("SELECT * FROM {} ORDER BY {}").format(
        sql.Identifier(table), sql.Identifier(KEYS[table])))
    names = [d.name for d in cur.description]
    df = pd.DataFrame(cur.fetchall(), columns=names).replace({None: np.nan})
    for column in NUMBER_COLUMNS.get(table, []):
        if column in df.columns and df[column].notna().all() and len(df) and (df[column] % 1 == 0).all():
            df[column] = df[column].astype("int64")
    return normalize_types(table, df)


def read_sheets(names=None):
    if not using_database():
        return excel_store.read_sheets(names)
    wanted = list(TABLES) if names is None else ([names] if isinstance(names, str) else list(names))
    with connect() as conn, conn.cursor() as cur:
        return {name: read_table(cur, name) for name in wanted}


def save_rows(cur, table, df, key, update_columns=None, delete_missing=False):
    from psycopg import sql
    columns = [str(c) for c in df.columns]
    ensure_columns(cur, table, columns)
    kinds = [column_kind(table, c) for c in columns]
    rows = [[convert(v, k) for v, k in zip(row, kinds)] for row in df.itertuples(index=False, name=None)]
    ident = [sql.Identifier(c) for c in columns]
    changing = [c for c in columns if c != key and (update_columns is None or c in update_columns)]
    insert = sql.SQL("INSERT INTO {t} ({cols}) VALUES ({vals})").format(
        t=sql.Identifier(table), cols=sql.SQL(", ").join(ident),
        vals=sql.SQL(", ").join(sql.Placeholder() * len(columns)))
    if changing:
        assign = sql.SQL(", ").join(sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in changing)
        old = sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(table), sql.Identifier(c)) for c in changing)
        new = sql.SQL(", ").join(sql.SQL("EXCLUDED.{}").format(sql.Identifier(c)) for c in changing)
        insert += sql.SQL(" ON CONFLICT ({k}) DO UPDATE SET {a} WHERE ({o}) IS DISTINCT FROM ({n})").format(
            k=sql.Identifier(key), a=assign, o=old, n=new)
    else:
        insert += sql.SQL(" ON CONFLICT ({k}) DO NOTHING").format(k=sql.Identifier(key))
    if rows:
        cur.executemany(insert, rows)
    if delete_missing:
        ids = [str(r[columns.index(key)]) for r in rows]
        cur.execute(sql.SQL("DELETE FROM {} WHERE NOT ({} = ANY(%s))").format(
            sql.Identifier(table), sql.Identifier(key)), (ids,))


def write_sheets(updates):
    if not using_database():
        return excel_store.write_sheets(updates)
    with connect() as conn, conn.cursor() as cur:
        for name, df in updates.items():
            save_rows(cur, name, normalize_types(name, df), KEYS[name], delete_missing=True)


def upsert_rows(sheet, rows, id_column, fields=None):
    if not using_database():
        return excel_store.upsert_rows(sheet, rows, id_column, fields)
    with connect() as conn, conn.cursor() as cur:
        for row in rows:
            frame = pd.DataFrame([row], columns=list(row.keys()))
            save_rows(cur, sheet, normalize_types(sheet, frame), id_column,
                      update_columns=None if fields is None else list(fields))
        return read_table(cur, sheet)


def append_audit(actor, entity, entity_id, action, field="", old_value="", new_value="", note=""):
    if not using_database():
        return excel_store.append_audit(actor, entity, entity_id, action, field, old_value, new_value, note)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(log_id FROM 2) AS integer)), 0) + 1 "
                    "FROM audit_log WHERE log_id ~ '^L[0-9]+$'")
        number = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO audit_log (log_id, timestamp, actor, entity, entity_id, action, field, old_value, "
            "new_value, note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (f"L{number:04d}", datetime.now().replace(microsecond=0), str(actor or "system"), entity,
             str(entity_id), action, field, str(old_value), str(new_value), note))
