"""SQL Server storage backend for JOOD, using the current Windows account."""
import os
import urllib.parse

import pandas as pd
from sqlalchemy import create_engine, text

SERVER = os.getenv("JOOD_SQL_SERVER", r"KASOOOM\SQLEXPRESS")
DATABASE = os.getenv("JOOD_SQL_DATABASE", "JOODs")
_odbc = (
    "DRIVER={ODBC Driver 18 for SQL Server};"
    f"SERVER={SERVER};DATABASE={DATABASE};"
    "Trusted_Connection=yes;Encrypt=yes;TrustServerCertificate=yes;"
)
_engine = create_engine(
    "mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(_odbc),
    fast_executemany=True,
)
_ALLOWED = {"users", "donations", "requests", "transactions", "admins",
            "audit_log", "medicines_catalog"}


def read_sheets(names=None):
    names = list(_ALLOWED) if names is None else ([names] if isinstance(names, str) else list(names))
    result = {}
    with _engine.connect() as conn:
        for name in names:
            if name not in _ALLOWED:
                raise ValueError(f"Unknown JOOD SQL table: {name}")
            result[name] = pd.read_sql_query(text(f"SELECT * FROM dbo.[{name}]"), conn)
    return result


def write_sheets(updates):
    """Replace table contents while retaining SQL table definitions."""
    if not updates:
        return
    for name in updates:
        if name not in _ALLOWED:
            raise ValueError(f"Unknown JOOD SQL table: {name}")
    # Stage each DataFrame first. Then swap contents inside one SQL transaction.
    with _engine.begin() as conn:
        for name, frame in updates.items():
            stage = f"jood_stage_{name}"
            frame.to_sql(stage, conn, schema="dbo", if_exists="replace", index=False,
                         chunksize=500, method=None)
            cols = list(frame.columns)
            if not cols:
                conn.execute(text(f"DELETE FROM dbo.[{name}]"))
            else:
                quoted = ", ".join(f"[{c}]" for c in cols)
                conn.execute(text(f"DELETE FROM dbo.[{name}]"))
                conn.execute(text(f"INSERT INTO dbo.[{name}] ({quoted}) SELECT {quoted} FROM dbo.[{stage}]"))
            conn.execute(text(f"DROP TABLE dbo.[{stage}]"))


def append_audit(actor, entity, entity_id, action, field="", old_value="", new_value="", note=""):
    current = read_sheets("audit_log")["audit_log"]
    numbers = pd.to_numeric(current.get("log_id", pd.Series(dtype=str)).astype("string").str[1:], errors="coerce")
    next_number = 1 if numbers.dropna().empty else int(numbers.max()) + 1
    row = {"log_id": f"L{next_number:04d}", "timestamp": pd.Timestamp.now().floor("s"),
           "actor": str(actor or "system"), "entity": entity, "entity_id": str(entity_id),
           "action": action, "field": field, "old_value": str(old_value),
           "new_value": str(new_value), "note": note}
    for col in row:
        if col not in current.columns:
            current[col] = pd.NA
    write_sheets({"audit_log": pd.concat([current, pd.DataFrame([row])], ignore_index=True)})
