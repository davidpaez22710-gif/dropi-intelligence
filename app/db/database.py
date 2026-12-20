from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS snapshot_runs (
    run_id TEXT PRIMARY KEY,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    source TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED')),
    items_ingested INTEGER NOT NULL DEFAULT 0,
    payload_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY,
    sku TEXT,
    name TEXT NOT NULL,
    product_type TEXT NOT NULL CHECK (product_type IN ('SIMPLE', 'VARIABLE')),
    supplier_id INTEGER,
    supplier_name TEXT NOT NULL DEFAULT 'UNKNOWN',
    warehouse_id TEXT NOT NULL DEFAULT 'UNKNOWN',
    origin_city TEXT NOT NULL DEFAULT 'UNKNOWN',
    currency TEXT NOT NULL DEFAULT 'USD',
    categories_json TEXT NOT NULL DEFAULT '[]',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_variants (
    variant_id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL,
    sku TEXT,
    attributes_json TEXT NOT NULL DEFAULT '[]',
    is_active INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stock_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    product_id INTEGER NOT NULL,
    variant_id INTEGER,
    sale_price_usd TEXT NOT NULL,
    suggested_price_usd TEXT,
    stock_qty INTEGER NOT NULL CHECK (stock_qty >= 0),
    delta_stock INTEGER,
    inventory_signal TEXT NOT NULL DEFAULT 'BASELINE'
        CHECK (inventory_signal IN ('BASELINE', 'NO_CHANGE', 'INVENTORY_DECREASE_SIGNAL', 'INVENTORY_INCREASE_SIGNAL')),
    captured_at_utc TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES snapshot_runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE CASCADE,
    FOREIGN KEY (variant_id) REFERENCES product_variants(variant_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_stock_snapshots_product_captured
    ON stock_snapshots (product_id, variant_id, captured_at_utc DESC);

CREATE TABLE IF NOT EXISTS shipping_quotes (
    quote_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    product_id INTEGER NOT NULL,
    city_id INTEGER NOT NULL,
    city_name TEXT NOT NULL,
    carrier TEXT NOT NULL,
    service TEXT NOT NULL DEFAULT 'normal',
    shipping_cost_usd TEXT NOT NULL,
    cash_on_delivery INTEGER NOT NULL DEFAULT 1,
    captured_at_utc TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES snapshot_runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shipping_quotes_product_city
    ON shipping_quotes (product_id, city_id, captured_at_utc DESC);

CREATE TABLE IF NOT EXISTS order_statuses (
    status_key TEXT PRIMARY KEY,
    status_id TEXT NOT NULL,
    status_name TEXT NOT NULL,
    company TEXT,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('ALLOWED', 'DENIED')),
    reason TEXT NOT NULL
);
"""


class Database:
    """Gestor SQLite local en modo WAL con claves foráneas activas y queries parametrizadas."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def initialize(self) -> None:
        migrations_dir = Path(__file__).resolve().parent / "migrations"
        phase2a_path = migrations_dir / "phase2a_satellite_schema.sql"
        phase2b_path = migrations_dir / "phase2b_satellite_schema.sql"
        phase2a_sql = phase2a_path.read_text(encoding="utf-8") if phase2a_path.exists() else ""
        phase2b_sql = phase2b_path.read_text(encoding="utf-8") if phase2b_path.exists() else ""
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            if phase2a_sql:
                conn.executescript(phase2a_sql)
            if phase2b_sql:
                conn.executescript(phase2b_sql)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
