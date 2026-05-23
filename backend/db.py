"""
DuckDB setup. Loads the CSV once into an in-memory DB at startup.
All RCA queries run against this connection.
"""
import os
import duckdb
from pathlib import Path

DATA_PATH = Path(__file__).parent.parent / "data" / "quick_commerce_orders_gold_20260422.csv"

_conn: duckdb.DuckDBPyConnection | None = None


def get_conn() -> duckdb.DuckDBPyConnection:
    global _conn
    if _conn is None:
        _conn = duckdb.connect(database=":memory:")
        _conn.execute(f"""
            CREATE TABLE orders AS
            SELECT * FROM read_csv_auto('{DATA_PATH}', header=True)
        """)
        # Verify load
        count = _conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        print(f"[DB] Loaded {count} rows from CSV")
    return _conn


def get_available_dates() -> list[str]:
    """Return all dates available in the dataset."""
    conn = get_conn()
    rows = conn.execute("SELECT DISTINCT charge_date FROM orders ORDER BY charge_date").fetchall()
    return [str(r[0]) for r in rows]


def get_default_date() -> str:
    """Return the most recent date in the dataset."""
    dates = get_available_dates()
    return dates[-1] if dates else "2026-04-22"  # fallback only if DB is empty


def run_query(sql: str) -> list[dict]:
    """Execute SQL and return list of dicts."""
    conn = get_conn()
    rel = conn.execute(sql)
    cols = [desc[0] for desc in rel.description]
    rows = rel.fetchall()
    return [dict(zip(cols, row)) for row in rows]
