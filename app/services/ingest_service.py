from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from app.db.database import Database
from app.schemas.dropi import (
    DropiProductIn,
    SnapshotIngestRequest,
    SnapshotIngestResponse,
)


class AttributionConflictError(ValueError):
    """Error 409 cuando una cotización intenta atribuir una variante incompatible o sobre un producto SIMPLE."""


def compute_payload_sha256(payload: SnapshotIngestRequest) -> str:
    """Calcula SHA-256 canónico preservando el contrato histórico de Fase 1.

    Omite selectivamente los 3 campos opcionales nuevos de Fase 2A exclusivamente cuando son None,
    manteniendo intactas todas las claves y valores null legítimos de Fase 1.
    """
    dumped = payload.model_dump(mode="json")
    if dumped.get("capture_metadata") is None:
        dumped.pop("capture_metadata", None)
    for quote in dumped.get("shipping_quotes", []):
        if quote.get("variant_id") is None:
            quote.pop("variant_id", None)
        if quote.get("captured_at_utc") is None:
            quote.pop("captured_at_utc", None)

    canonical = json.dumps(
        dumped,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classify_inventory_signal(previous_stock: int | None, current_stock: int) -> tuple[int | None, str]:
    """Clasifica variación de stock SIN interpretarla jamás como venta confirmada."""
    if previous_stock is None:
        return None, "BASELINE"
    delta = current_stock - previous_stock
    if delta < 0:
        return delta, "INVENTORY_DECREASE_SIGNAL"
    if delta > 0:
        return delta, "INVENTORY_INCREASE_SIGNAL"
    return 0, "NO_CHANGE"


def _get_latest_stock(
    conn: sqlite3.Connection,
    product_id: int,
    variant_id: int | None,
) -> int | None:
    if variant_id is None:
        row = conn.execute(
            """
            SELECT stock_qty
            FROM stock_snapshots
            WHERE product_id = ? AND variant_id IS NULL
            ORDER BY snapshot_id DESC
            LIMIT 1
            """,
            (product_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT stock_qty
            FROM stock_snapshots
            WHERE product_id = ? AND variant_id = ?
            ORDER BY snapshot_id DESC
            LIMIT 1
            """,
            (product_id, variant_id),
        ).fetchone()
    return int(row["stock_qty"]) if row is not None else None


class IngestService:
    """Servicio transaccional de ingesta de snapshots validados desde Dropi MCP."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def ingest_snapshot(self, payload: SnapshotIngestRequest) -> SnapshotIngestResponse:
        run_id = str(uuid.uuid4())
        started_at = datetime.now(timezone.utc).isoformat()
        payload_sha256 = compute_payload_sha256(payload)

        products_count = 0
        variants_count = 0
        quotes_count = 0
        statuses_count = 0
        decrease_signals = 0

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO snapshot_runs (
                    run_id, started_at_utc, finished_at_utc, source,
                    schema_version, status, items_ingested, payload_sha256
                )
                VALUES (?, ?, NULL, ?, ?, 'RUNNING', 0, ?)
                """,
                (run_id, started_at, payload.source, payload.schema_version, payload_sha256),
            )

            for product in payload.products:
                v_count, dec_count = self._upsert_product_and_snapshots(
                    conn=conn,
                    run_id=run_id,
                    product=product,
                    currency=payload.currency,
                    captured_at=started_at,
                )
                products_count += 1
                variants_count += v_count
                decrease_signals += dec_count

            for quote in payload.shipping_quotes:
                if quote.variant_id is not None:
                    prod_row = conn.execute(
                        "SELECT product_type FROM products WHERE product_id = ?",
                        (quote.product_id,),
                    ).fetchone()
                    if prod_row is None or prod_row["product_type"] != "VARIABLE":
                        raise AttributionConflictError(
                            f"No se puede atribuir variant_id={quote.variant_id} a product_id={quote.product_id} (no es VARIABLE)."
                        )
                    var_row = conn.execute(
                        "SELECT product_id FROM product_variants WHERE variant_id = ?",
                        (quote.variant_id,),
                    ).fetchone()
                    if var_row is None or int(var_row["product_id"]) != quote.product_id:
                        raise AttributionConflictError(
                            f"variant_id={quote.variant_id} no pertenece a product_id={quote.product_id}."
                        )

                quote_ts = quote.captured_at_utc or started_at
                for carrier_opt in quote.carriers:
                    if carrier_opt.shipping_cost is None:
                        continue
                    cursor = conn.execute(
                        """
                        INSERT INTO shipping_quotes (
                            run_id, product_id, city_id, city_name, carrier,
                            service, shipping_cost_usd, cash_on_delivery, captured_at_utc
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            quote.product_id,
                            quote.city_id,
                            quote.city_name.upper(),
                            carrier_opt.carrier.upper(),
                            carrier_opt.service,
                            str(carrier_opt.shipping_cost),
                            1 if quote.cash_on_delivery else 0,
                            quote_ts,
                        ),
                    )
                    if quote.variant_id is not None:
                        conn.execute(
                            """
                            INSERT INTO shipping_quote_variants (quote_id, variant_id)
                            VALUES (?, ?)
                            """,
                            (int(cursor.lastrowid), quote.variant_id),
                        )
                    quotes_count += 1

            if payload.capture_metadata is not None:
                cm = payload.capture_metadata
                conn.execute(
                    """
                    INSERT INTO snapshot_run_metadata (
                        run_id, procedure_version, order_by, order_type,
                        page_size, normalized_filters_json, retries_affecting_integrity
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        cm.procedure_version,
                        cm.order_by,
                        cm.order_type,
                        cm.page_size,
                        json.dumps(cm.normalized_filters, sort_keys=True, ensure_ascii=False),
                        cm.retries_affecting_integrity,
                    ),
                )
                for cat in cm.categories:
                    conn.execute(
                        """
                        INSERT INTO snapshot_run_category_results (
                            run_id, category_id, category_name, pages_requested,
                            pages_succeeded, pages_failed, items_received,
                            errors_count, retries_count, stop_reason, scope_completeness
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            cat.category_id,
                            cat.category_name,
                            cat.pages_requested,
                            cat.pages_succeeded,
                            cat.pages_failed,
                            cat.items_received,
                            cat.errors_count,
                            cat.retries_count,
                            cat.stop_reason,
                            cat.scope_completeness,
                        ),
                    )

            for status in payload.statuses:
                status_key = f"{status.company or 'GENERIC'}::{status.id}"
                conn.execute(
                    """
                    INSERT INTO order_statuses (status_key, status_id, status_name, company, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(status_key) DO UPDATE SET
                        status_name = excluded.status_name,
                        company = excluded.company,
                        updated_at_utc = excluded.updated_at_utc
                    """,
                    (status_key, status.id, status.name, status.company, started_at),
                )
                statuses_count += 1

            finished_at = datetime.now(timezone.utc).isoformat()
            total_items = products_count + quotes_count + statuses_count
            conn.execute(
                """
                UPDATE snapshot_runs
                SET finished_at_utc = ?, status = 'COMPLETED', items_ingested = ?
                WHERE run_id = ?
                """,
                (finished_at, total_items, run_id),
            )

        return SnapshotIngestResponse(
            run_id=run_id,
            status="COMPLETED",
            payload_sha256=payload_sha256,
            products_ingested=products_count,
            variants_ingested=variants_count,
            quotes_ingested=quotes_count,
            statuses_ingested=statuses_count,
            inventory_decrease_signals=decrease_signals,
        )

    def _upsert_product_and_snapshots(
        self,
        *,
        conn: sqlite3.Connection,
        run_id: str,
        product: DropiProductIn,
        currency: str,
        captured_at: str,
    ) -> tuple[int, int]:
        categories_json = json.dumps(product.categories, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO products (
                product_id, sku, name, product_type, supplier_id,
                supplier_name, warehouse_id, origin_city, currency,
                categories_json, first_seen_at, last_seen_at
            )
            VALUES (?, ?, ?, ?, ?, 'UNKNOWN', 'UNKNOWN', 'UNKNOWN', ?, ?, ?, ?)
            ON CONFLICT(product_id) DO UPDATE SET
                sku = excluded.sku,
                name = excluded.name,
                product_type = excluded.product_type,
                supplier_id = excluded.supplier_id,
                supplier_name = 'UNKNOWN',
                warehouse_id = 'UNKNOWN',
                origin_city = 'UNKNOWN',
                currency = excluded.currency,
                categories_json = excluded.categories_json,
                last_seen_at = excluded.last_seen_at
            """,
            (
                product.id,
                product.sku,
                product.name,
                product.product_type,
                product.supplier_id,
                currency,
                categories_json,
                captured_at,
                captured_at,
            ),
        )

        variants_ingested = 0
        decrease_signals = 0

        if product.product_type == "SIMPLE":
            prev_stock = _get_latest_stock(conn, product.id, None)
            delta, signal = _classify_inventory_signal(prev_stock, product.stock)
            if signal == "INVENTORY_DECREASE_SIGNAL":
                decrease_signals += 1

            conn.execute(
                """
                INSERT INTO stock_snapshots (
                    run_id, product_id, variant_id, sale_price_usd, suggested_price_usd,
                    stock_qty, delta_stock, inventory_signal, captured_at_utc
                )
                VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    product.id,
                    str(product.sale_price),
                    str(product.suggested_price) if product.suggested_price is not None else None,
                    product.stock,
                    delta,
                    signal,
                    captured_at,
                ),
            )
        else:
            # Regla obligatoria: en VARIABLE ignorar root.stock y procesar variations[].stock individualmente
            for variant in product.variations:
                attrs_json = json.dumps(
                    [attr.model_dump() for attr in variant.attributes],
                    ensure_ascii=False,
                )
                conn.execute(
                    """
                    INSERT INTO product_variants (variant_id, product_id, sku, attributes_json, is_active)
                    VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(variant_id) DO UPDATE SET
                        sku = excluded.sku,
                        attributes_json = excluded.attributes_json,
                        is_active = 1
                    """,
                    (variant.id, product.id, variant.sku, attrs_json),
                )

                prev_stock = _get_latest_stock(conn, product.id, variant.id)
                delta, signal = _classify_inventory_signal(prev_stock, variant.stock)
                if signal == "INVENTORY_DECREASE_SIGNAL":
                    decrease_signals += 1

                conn.execute(
                    """
                    INSERT INTO stock_snapshots (
                        run_id, product_id, variant_id, sale_price_usd, suggested_price_usd,
                        stock_qty, delta_stock, inventory_signal, captured_at_utc
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        product.id,
                        variant.id,
                        str(variant.sale_price),
                        str(variant.suggested_price) if variant.suggested_price is not None else None,
                        variant.stock,
                        delta,
                        signal,
                        captured_at,
                    ),
                )
                variants_ingested += 1

        return variants_ingested, decrease_signals
