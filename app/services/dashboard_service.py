from __future__ import annotations

import json
from decimal import Decimal
from typing import Literal

from app.config import Settings, settings as default_settings
from app.db.database import Database
from app.schemas.dashboard import (
    AuditLogEntry,
    AuditLogResponse,
    DashboardSummaryResponse,
    ProductDetailResponse,
    ProductSimulateRequest,
    ProductSimulateResponse,
    ProductVariantDetail,
    ShippingQuoteRecord,
    SnapshotRunDetailItem,
    SnapshotRunDetailResponse,
    SnapshotRunsResponse,
    SnapshotRunSummary,
    StockSnapshotHistoryItem,
)
from app.services.scoring import (
    ScoringService,
    calculate_cod_unit_economics,
    compute_dropi_score_v1,
    evaluate_gatekeeper,
)


class ProductNotFoundError(LookupError):
    """El producto solicitado no existe en SQLite."""


class RunNotFoundError(LookupError):
    """La corrida de snapshot solicitada no existe en SQLite."""


class DashboardQueryService:
    """Consultas estrictamente de solo lectura y simulaciones stateless sobre SQLite WAL."""

    def __init__(self, db: Database, cfg: Settings = default_settings) -> None:
        self.db = db
        self.cfg = cfg
        self.scoring = ScoringService(db=db, cfg=cfg)

    def get_dashboard_summary(self) -> DashboardSummaryResponse:
        radar = self.scoring.evaluate_opportunities(include_rejected=True)

        simple_count = sum(1 for o in radar.opportunities if o.product_type == "SIMPLE")
        variable_count = sum(1 for o in radar.opportunities if o.product_type == "VARIABLE")
        low_stock = sum(
            1
            for o in radar.opportunities
            if 0 < o.computed_total_stock < self.cfg.min_stock_threshold
        )
        partial_oos = sum(
            1 for o in radar.opportunities if o.availability_status == "PARTIAL_VARIANT_OOS"
        )
        full_oos = sum(
            1 for o in radar.opportunities if o.availability_status == "FULL_PRODUCT_OOS"
        )
        oos_variants_total = sum(len(o.oos_variants_alerts) for o in radar.opportunities)

        with self.db.connection() as conn:
            journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0])
            integrity_rows = conn.execute("PRAGMA integrity_check;").fetchall()
            integrity_ok = len(integrity_rows) == 1 and str(integrity_rows[0][0]).lower() == "ok"

            total_runs = int(conn.execute("SELECT COUNT(*) FROM snapshot_runs").fetchone()[0])
            latest_run = conn.execute(
                """
                SELECT run_id, started_at_utc, finished_at_utc, status
                FROM snapshot_runs
                ORDER BY started_at_utc DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()

        return DashboardSummaryResponse(
            total_products=radar.total_evaluated,
            simple_products=simple_count,
            variable_products=variable_count,
            eligible_products=radar.total_passed_gatekeeper,
            rejected_products=radar.total_evaluated - radar.total_passed_gatekeeper,
            low_stock_products=low_stock,
            partial_variant_oos_products=partial_oos,
            full_product_oos_products=full_oos,
            oos_variants_total=oos_variants_total,
            latest_ingest_at_utc=(
                latest_run["finished_at_utc"] or latest_run["started_at_utc"]
                if latest_run is not None
                else None
            ),
            latest_run_id=latest_run["run_id"] if latest_run is not None else None,
            latest_run_status=latest_run["status"] if latest_run is not None else None,
            total_runs=total_runs,
            sqlite_journal_mode=journal_mode,
            sqlite_integrity_ok=integrity_ok,
        )

    def get_product_detail(self, product_id: int) -> ProductDetailResponse:
        with self.db.connection() as conn:
            prod = conn.execute(
                """
                SELECT product_id, sku, name, product_type, supplier_id,
                       supplier_name, warehouse_id, origin_city, currency,
                       categories_json, first_seen_at, last_seen_at
                FROM products
                WHERE product_id = ?
                """,
                (product_id,),
            ).fetchone()
            if prod is None:
                raise ProductNotFoundError(f"Producto {product_id} no encontrado.")

            product_type: Literal["SIMPLE", "VARIABLE"] = prod["product_type"]
            (
                computed_total_stock,
                availability_status,
                supplier_price,
                suggested_price,
                active_variants_count,
                total_variants_count,
                oos_alerts,
                signals,
            ) = self.scoring._load_latest_inventory(conn, product_id, product_type)
            worst_case_shipping, shipping_source = self.scoring._load_worst_case_shipping(conn, product_id)

            variants: list[ProductVariantDetail] = []
            if product_type == "VARIABLE":
                v_rows = conn.execute(
                    """
                    SELECT pv.variant_id, pv.sku, pv.attributes_json,
                           ss.sale_price_usd, ss.suggested_price_usd, ss.stock_qty,
                           ss.delta_stock, ss.inventory_signal, ss.captured_at_utc
                    FROM product_variants pv
                    JOIN stock_snapshots ss ON ss.snapshot_id = (
                        SELECT MAX(s2.snapshot_id)
                        FROM stock_snapshots s2
                        WHERE s2.product_id = pv.product_id AND s2.variant_id = pv.variant_id
                    )
                    WHERE pv.product_id = ?
                    ORDER BY pv.variant_id ASC
                    """,
                    (product_id,),
                ).fetchall()
                for r in v_rows:
                    qty = int(r["stock_qty"])
                    variants.append(
                        ProductVariantDetail(
                            variant_id=int(r["variant_id"]),
                            sku=r["sku"],
                            attributes=json.loads(r["attributes_json"]),
                            stock_qty=qty,
                            sale_price_usd=Decimal(r["sale_price_usd"]),
                            suggested_price_usd=(
                                Decimal(r["suggested_price_usd"])
                                if r["suggested_price_usd"] is not None
                                else None
                            ),
                            is_oos=(qty == 0),
                            delta_stock=r["delta_stock"],
                            inventory_signal=r["inventory_signal"],
                            captured_at_utc=r["captured_at_utc"],
                        )
                    )

            hist_rows = conn.execute(
                """
                SELECT snapshot_id, run_id, variant_id, sale_price_usd, suggested_price_usd,
                       stock_qty, delta_stock, inventory_signal, captured_at_utc
                FROM stock_snapshots
                WHERE product_id = ?
                ORDER BY snapshot_id DESC
                LIMIT 100
                """,
                (product_id,),
            ).fetchall()
            snapshot_history = [
                StockSnapshotHistoryItem(
                    snapshot_id=int(r["snapshot_id"]),
                    run_id=r["run_id"],
                    variant_id=r["variant_id"],
                    sale_price_usd=Decimal(r["sale_price_usd"]),
                    suggested_price_usd=(
                        Decimal(r["suggested_price_usd"])
                        if r["suggested_price_usd"] is not None
                        else None
                    ),
                    stock_qty=int(r["stock_qty"]),
                    delta_stock=r["delta_stock"],
                    inventory_signal=r["inventory_signal"],
                    captured_at_utc=r["captured_at_utc"],
                )
                for r in hist_rows
            ]

            quote_rows = conn.execute(
                """
                SELECT run_id, city_id, city_name, carrier, service,
                       shipping_cost_usd, cash_on_delivery, captured_at_utc
                FROM shipping_quotes
                WHERE product_id = ?
                  AND run_id = (
                      SELECT run_id FROM shipping_quotes
                      WHERE product_id = ?
                      ORDER BY quote_id DESC
                      LIMIT 1
                  )
                ORDER BY city_name ASC, CAST(shipping_cost_usd AS REAL) ASC
                """,
                (product_id, product_id),
            ).fetchall()
            shipping_quotes = [
                ShippingQuoteRecord(
                    run_id=r["run_id"],
                    city_id=int(r["city_id"]),
                    city_name=r["city_name"],
                    carrier=r["carrier"],
                    service=r["service"],
                    shipping_cost_usd=Decimal(r["shipping_cost_usd"]),
                    cash_on_delivery=bool(r["cash_on_delivery"]),
                    captured_at_utc=r["captured_at_utc"],
                )
                for r in quote_rows
            ]

        projected_price = suggested_price if suggested_price is not None else supplier_price
        financials = calculate_cod_unit_economics(
            projected_sale_price_usd=projected_price,
            supplier_price_usd=supplier_price,
            worst_case_shipping_usd=worst_case_shipping,
            shipping_source=shipping_source,
            return_rate=self.cfg.default_return_rate,
            return_shipping_multiplier=self.cfg.default_return_shipping_multiplier,
            cod_fees_usd=self.cfg.default_cod_fees_usd,
            estimated_cpa_usd=self.cfg.default_estimated_cpa_usd,
        )
        gatekeeper = evaluate_gatekeeper(
            financials=financials,
            computed_total_stock=computed_total_stock,
            availability_status=availability_status,
            cfg=self.cfg,
        )
        score = compute_dropi_score_v1(
            gatekeeper=gatekeeper,
            financials=financials,
            computed_total_stock=computed_total_stock,
            availability_status=availability_status,
            has_decrease_signal=("INVENTORY_DECREASE_SIGNAL" in signals),
        )

        return ProductDetailResponse(
            product_id=product_id,
            sku=prod["sku"],
            name=prod["name"],
            product_type=product_type,
            supplier_id=prod["supplier_id"],
            supplier_name="UNKNOWN",
            warehouse_id="UNKNOWN",
            origin_city="UNKNOWN",
            currency="USD",
            categories=json.loads(prod["categories_json"]),
            first_seen_at=prod["first_seen_at"],
            last_seen_at=prod["last_seen_at"],
            availability_status=availability_status,
            computed_total_stock=computed_total_stock,
            active_variants_count=active_variants_count,
            total_variants_count=total_variants_count,
            variants=variants,
            oos_variants_alerts=oos_alerts,
            inventory_signals=sorted(set(signals)),
            snapshot_history=snapshot_history,
            shipping_quotes=shipping_quotes,
            financials=financials,
            gatekeeper=gatekeeper,
            dropi_score_v1=score,
            same_warehouse_bundles_enabled=self.cfg.enable_same_warehouse_bundles,
        )

    def simulate_product(
        self,
        product_id: int,
        req: ProductSimulateRequest,
    ) -> ProductSimulateResponse:
        """Simulación What-If 100% stateless en Decimal: lee de SQLite, nunca escribe."""
        detail = self.get_product_detail(product_id)

        projected_price = (
            req.projected_sale_price_usd
            if req.projected_sale_price_usd is not None
            else detail.financials.projected_sale_price_usd
        )
        estimated_cpa = (
            req.estimated_cpa_usd
            if req.estimated_cpa_usd is not None
            else self.cfg.default_estimated_cpa_usd
        )
        return_rate = (
            req.return_rate
            if req.return_rate is not None
            else self.cfg.default_return_rate
        )
        cod_fees = (
            req.cod_fees_usd
            if req.cod_fees_usd is not None
            else self.cfg.default_cod_fees_usd
        )

        financials = calculate_cod_unit_economics(
            projected_sale_price_usd=projected_price,
            supplier_price_usd=detail.financials.supplier_price_usd,
            worst_case_shipping_usd=detail.financials.worst_case_shipping_usd,
            shipping_source=detail.financials.shipping_source,
            return_rate=return_rate,
            return_shipping_multiplier=self.cfg.default_return_shipping_multiplier,
            cod_fees_usd=cod_fees,
            estimated_cpa_usd=estimated_cpa,
        )
        gatekeeper = evaluate_gatekeeper(
            financials=financials,
            computed_total_stock=detail.computed_total_stock,
            availability_status=detail.availability_status,
            cfg=self.cfg,
        )
        score = compute_dropi_score_v1(
            gatekeeper=gatekeeper,
            financials=financials,
            computed_total_stock=detail.computed_total_stock,
            availability_status=detail.availability_status,
            has_decrease_signal=("INVENTORY_DECREASE_SIGNAL" in detail.inventory_signals),
        )

        return ProductSimulateResponse(
            product_id=detail.product_id,
            name=detail.name,
            financials=financials,
            gatekeeper=gatekeeper,
            dropi_score_v1=score,
        )

    def list_runs(self, limit: int = 50) -> SnapshotRunsResponse:
        with self.db.connection() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM snapshot_runs").fetchone()[0])
            rows = conn.execute(
                """
                SELECT sr.run_id, sr.started_at_utc, sr.finished_at_utc, sr.source,
                       sr.schema_version, sr.status, sr.items_ingested, sr.payload_sha256,
                       (SELECT COUNT(DISTINCT product_id) FROM stock_snapshots ss WHERE ss.run_id = sr.run_id) AS products_count,
                       (SELECT COUNT(*) FROM stock_snapshots ss WHERE ss.run_id = sr.run_id AND ss.variant_id IS NOT NULL) AS variants_count,
                       (SELECT COUNT(*) FROM shipping_quotes sq WHERE sq.run_id = sr.run_id) AS quotes_count,
                       (SELECT COUNT(*) FROM snapshot_runs prev
                        WHERE prev.payload_sha256 = sr.payload_sha256 AND prev.rowid < sr.rowid) AS prior_same_hash
                FROM snapshot_runs sr
                ORDER BY sr.started_at_utc DESC, sr.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        runs = [
            SnapshotRunSummary(
                run_id=r["run_id"],
                started_at_utc=r["started_at_utc"],
                finished_at_utc=r["finished_at_utc"],
                source=r["source"],
                schema_version=r["schema_version"],
                status=r["status"],
                items_ingested=int(r["items_ingested"]),
                payload_sha256=r["payload_sha256"],
                products_count=int(r["products_count"]),
                variants_count=int(r["variants_count"]),
                quotes_count=int(r["quotes_count"]),
                is_idempotent_repeat=(int(r["prior_same_hash"]) > 0),
            )
            for r in rows
        ]
        return SnapshotRunsResponse(total_runs=total, runs=runs)

    def get_run_detail(self, run_id: str) -> SnapshotRunDetailResponse:
        with self.db.connection() as conn:
            r = conn.execute(
                """
                SELECT sr.run_id, sr.started_at_utc, sr.finished_at_utc, sr.source,
                       sr.schema_version, sr.status, sr.items_ingested, sr.payload_sha256,
                       (SELECT COUNT(DISTINCT product_id) FROM stock_snapshots ss WHERE ss.run_id = sr.run_id) AS products_count,
                       (SELECT COUNT(*) FROM stock_snapshots ss WHERE ss.run_id = sr.run_id AND ss.variant_id IS NOT NULL) AS variants_count,
                       (SELECT COUNT(*) FROM shipping_quotes sq WHERE sq.run_id = sr.run_id) AS quotes_count,
                       (SELECT COUNT(*) FROM snapshot_runs prev
                        WHERE prev.payload_sha256 = sr.payload_sha256 AND prev.rowid < sr.rowid) AS prior_same_hash
                FROM snapshot_runs sr
                WHERE sr.run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if r is None:
                raise RunNotFoundError(f"Snapshot run '{run_id}' no encontrado.")

            run_summary = SnapshotRunSummary(
                run_id=r["run_id"],
                started_at_utc=r["started_at_utc"],
                finished_at_utc=r["finished_at_utc"],
                source=r["source"],
                schema_version=r["schema_version"],
                status=r["status"],
                items_ingested=int(r["items_ingested"]),
                payload_sha256=r["payload_sha256"],
                products_count=int(r["products_count"]),
                variants_count=int(r["variants_count"]),
                quotes_count=int(r["quotes_count"]),
                is_idempotent_repeat=(int(r["prior_same_hash"]) > 0),
            )

            snap_rows = conn.execute(
                """
                SELECT ss.product_id, p.name, p.product_type, ss.variant_id,
                       ss.sale_price_usd, ss.suggested_price_usd, ss.stock_qty,
                       ss.delta_stock, ss.inventory_signal, ss.captured_at_utc
                FROM stock_snapshots ss
                JOIN products p ON p.product_id = ss.product_id
                WHERE ss.run_id = ?
                ORDER BY ss.product_id ASC, ss.variant_id ASC
                """,
                (run_id,),
            ).fetchall()
            snapshots = [
                SnapshotRunDetailItem(
                    product_id=int(row["product_id"]),
                    name=row["name"],
                    product_type=row["product_type"],
                    variant_id=row["variant_id"],
                    sale_price_usd=Decimal(row["sale_price_usd"]),
                    suggested_price_usd=(
                        Decimal(row["suggested_price_usd"])
                        if row["suggested_price_usd"] is not None
                        else None
                    ),
                    stock_qty=int(row["stock_qty"]),
                    delta_stock=row["delta_stock"],
                    inventory_signal=row["inventory_signal"],
                    captured_at_utc=row["captured_at_utc"],
                )
                for row in snap_rows
            ]

            quote_rows = conn.execute(
                """
                SELECT run_id, city_id, city_name, carrier, service,
                       shipping_cost_usd, cash_on_delivery, captured_at_utc
                FROM shipping_quotes
                WHERE run_id = ?
                ORDER BY product_id ASC, city_name ASC, CAST(shipping_cost_usd AS REAL) ASC
                """,
                (run_id,),
            ).fetchall()
            quotes = [
                ShippingQuoteRecord(
                    run_id=row["run_id"],
                    city_id=int(row["city_id"]),
                    city_name=row["city_name"],
                    carrier=row["carrier"],
                    service=row["service"],
                    shipping_cost_usd=Decimal(row["shipping_cost_usd"]),
                    cash_on_delivery=bool(row["cash_on_delivery"]),
                    captured_at_utc=row["captured_at_utc"],
                )
                for row in quote_rows
            ]

        return SnapshotRunDetailResponse(
            run=run_summary,
            snapshots=snapshots,
            shipping_quotes=quotes,
        )

    def list_audit_logs(self, limit: int = 100) -> AuditLogResponse:
        with self.db.connection() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])
            denied = int(
                conn.execute("SELECT COUNT(*) FROM audit_log WHERE decision = 'DENIED'").fetchone()[0]
            )
            rows = conn.execute(
                """
                SELECT audit_id, timestamp_utc, actor, tool_name, decision, reason
                FROM audit_log
                ORDER BY audit_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        entries = [
            AuditLogEntry(
                audit_id=int(r["audit_id"]),
                timestamp_utc=r["timestamp_utc"],
                actor=r["actor"],
                tool_name=r["tool_name"],
                decision=r["decision"],
                reason=r["reason"],
            )
            for r in rows
        ]
        return AuditLogResponse(total_entries=total, denied_count=denied, entries=entries)
