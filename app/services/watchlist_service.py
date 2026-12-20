from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.config import Settings, settings as default_settings
from app.db.database import Database
from app.schemas.phase2a import (
    DestinationQuoteStatus,
    ExcludedQuoteCandidate,
    PendingQuotePlanItem,
    QuoteBlockReason,
    QuotePlanResponse,
    VariantSelectionMode,
    WatchlistAvailabilityStatus,
    WatchlistDeleteResponse,
    WatchlistItemResponse,
    WatchlistListResponse,
    WatchlistPriority,
    WatchlistReason,
    WatchlistUpsertRequest,
)
from app.services.dashboard_service import ProductNotFoundError
from app.services.research_links_service import build_ecuador_research_links
from app.services.scoring import (
    GUAYAQUIL_CITY_ID,
    QUITO_CITY_ID,
    ScoringService,
    calculate_cod_unit_economics,
    compute_dropi_score_v1,
    evaluate_gatekeeper,
)

PRIORITY_ORDER = {"HIGH": 1, "MEDIUM": 2, "LOW": 3}


class WatchlistConflictError(ValueError):
    """Error 409 por variante incompatible o intento de fijar variante en producto SIMPLE."""


class VariantNotFoundError(LookupError):
    """Error 404 cuando target_variant_id no existe en product_variants."""


def _parse_utc_timestamp(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


class WatchlistService:
    """Watchlist local Zero-PII (sin notes) y planificador declarativo de cotización (v4.2)."""

    def __init__(self, db: Database, cfg: Settings = default_settings) -> None:
        self.db = db
        self.cfg = cfg
        self.scoring = ScoringService(db=db, cfg=cfg)

    def upsert_item(self, product_id: int, req: WatchlistUpsertRequest) -> WatchlistItemResponse:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            prod = conn.execute(
                "SELECT product_id, product_type FROM products WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            if prod is None:
                raise ProductNotFoundError(f"Producto {product_id} no encontrado.")

            if req.target_variant_id is not None:
                if prod["product_type"] != "VARIABLE":
                    raise WatchlistConflictError(
                        f"Producto {product_id} es SIMPLE y no admite target_variant_id."
                    )
                var = conn.execute(
                    "SELECT variant_id, product_id FROM product_variants WHERE variant_id = ?",
                    (req.target_variant_id,),
                ).fetchone()
                if var is None:
                    raise VariantNotFoundError(
                        f"Variante {req.target_variant_id} no encontrada."
                    )
                if int(var["product_id"]) != product_id:
                    raise WatchlistConflictError(
                        f"Variante {req.target_variant_id} no pertenece al producto {product_id}."
                    )

            conn.execute(
                """
                INSERT INTO watchlist_items (
                    product_id, priority, watch_reason, target_variant_id,
                    created_at_utc, updated_at_utc
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id) DO UPDATE SET
                    priority = excluded.priority,
                    watch_reason = excluded.watch_reason,
                    target_variant_id = excluded.target_variant_id,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    product_id,
                    req.priority,
                    req.watch_reason,
                    req.target_variant_id,
                    now_utc,
                    now_utc,
                ),
            )

        return self.get_item(product_id)

    def delete_item(self, product_id: int) -> WatchlistDeleteResponse:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM watchlist_items WHERE product_id = ?",
                (product_id,),
            )
            deleted = cur.rowcount > 0
        return WatchlistDeleteResponse(
            product_id=product_id,
            deleted=deleted,
            status="DELETED" if deleted else "ALREADY_ABSENT",
        )

    def get_item(self, product_id: int) -> WatchlistItemResponse:
        now_utc = datetime.now(timezone.utc)
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT w.product_id, w.priority, w.watch_reason, w.target_variant_id,
                       w.created_at_utc, w.updated_at_utc,
                       p.name, p.product_type
                FROM watchlist_items w
                JOIN products p ON p.product_id = w.product_id
                WHERE w.product_id = ?
                """,
                (product_id,),
            ).fetchone()
            if row is None:
                raise ProductNotFoundError(f"Producto {product_id} no está en Watchlist.")
            return self._build_watchlist_item(conn, row, now_utc)

    def list_items(
        self,
        *,
        priority: WatchlistPriority | None = None,
        watch_reason: WatchlistReason | None = None,
        only_pending_quotes: bool = False,
        now_utc: datetime | None = None,
    ) -> WatchlistListResponse:
        ref_now = now_utc or datetime.now(timezone.utc)
        clauses: list[str] = []
        params: list[object] = []
        if priority is not None:
            clauses.append("w.priority = ?")
            params.append(priority)
        if watch_reason is not None:
            clauses.append("w.watch_reason = ?")
            params.append(watch_reason)

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT w.product_id, w.priority, w.watch_reason, w.target_variant_id,
                       w.created_at_utc, w.updated_at_utc,
                       p.name, p.product_type
                FROM watchlist_items w
                JOIN products p ON p.product_id = w.product_id
                {where_sql}
                ORDER BY
                    CASE w.priority WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END ASC,
                    w.created_at_utc ASC,
                    w.product_id ASC
                """,
                params,
            ).fetchall()
            items = [self._build_watchlist_item(conn, r, ref_now) for r in rows]

        pending_count = sum(1 for it in items if it.needs_shipping_quote)
        blocked_count = sum(1 for it in items if it.quote_planning_blocked)
        if only_pending_quotes:
            items = [it for it in items if it.needs_shipping_quote]

        return WatchlistListResponse(
            total_items=len(items),
            items_with_pending_quotes=pending_count,
            items_blocked_for_quoting=blocked_count,
            quote_ttl_hours=self.cfg.quote_ttl_hours,
            clock_skew_tolerance_seconds=self.cfg.clock_skew_tolerance_seconds,
            items=items,
        )

    def build_quote_plan(
        self,
        *,
        max_calls_per_batch: int = 4,
        now_utc: datetime | None = None,
    ) -> QuotePlanResponse:
        """Generador 100% declarativo de lotes (2..4 llamadas) con regla anti-fragmentación."""
        wl = self.list_items(now_utc=now_utc)
        plan_items: list[PendingQuotePlanItem] = []
        excluded: list[ExcludedQuoteCandidate] = []

        batch_num = 1
        batch_used = 0

        for item in wl.items:
            if item.quote_planning_blocked and item.quote_planning_block_reason is not None:
                excluded.append(
                    ExcludedQuoteCandidate(
                        product_id=item.product_id,
                        exclusion_reason=item.quote_planning_block_reason,
                    )
                )
                continue

            missing_dests: list[tuple[Literal[802, 732], Literal["QUITO", "GUAYAQUIL"], DestinationQuoteStatus]] = []
            if item.quito_802 != "OBSERVED":
                missing_dests.append((802, "QUITO", item.quito_802))
            if item.guayaquil_732 != "OBSERVED":
                missing_dests.append((732, "GUAYAQUIL", item.guayaquil_732))

            if not missing_dests:
                excluded.append(
                    ExcludedQuoteCandidate(
                        product_id=item.product_id,
                        exclusion_reason="ALREADY_QUOTED_BOTH_DESTINATIONS",
                    )
                )
                continue

            needed_calls = len(missing_dests)
            # Regla anti-fragmentación: nunca dividir los 2 destinos de un mismo producto entre lotes
            if batch_used > 0 and (batch_used + needed_calls) > max_calls_per_batch:
                batch_num += 1
                batch_used = 0

            both_missing = len(missing_dests) == 2
            var_label = str(item.evaluated_variant_id) if item.evaluated_variant_id is not None else "SIMPLE"
            ref_run = item.source_run_id or "UNKNOWN"

            for city_id, city_name, dest_status in missing_dests:
                if dest_status == "VARIANT_UNATTRIBUTED":
                    inc_reason = "MISSING_VARIANT_ATTRIBUTED_QUOTE"
                elif dest_status == "EXPIRED":
                    inc_reason = "EXPIRED_QUOTE"
                elif dest_status in ("FUTURE_TIMESTAMP", "UNVERIFIABLE_TIMESTAMP"):
                    inc_reason = "UNVERIFIABLE_OR_FUTURE_QUOTE"
                elif both_missing:
                    inc_reason = "MISSING_BOTH_DESTINATIONS"
                elif city_id == 802:
                    inc_reason = "MISSING_QUITO_802"
                else:
                    inc_reason = "MISSING_GUAYAQUIL_732"

                plan_items.append(
                    PendingQuotePlanItem(
                        pending_quote_id=f"PQ-{item.product_id}-{var_label}-{city_id}",
                        suggested_batch_number=batch_num,
                        product_id=item.product_id,
                        product_name=item.name,
                        product_type=item.product_type,
                        variant_id=item.evaluated_variant_id,
                        destination_city_id=city_id,
                        destination_city_name=city_name,
                        reference_run_id=ref_run,
                        inclusion_reason=inc_reason,
                    )
                )
                batch_used += 1
                if batch_used >= max_calls_per_batch:
                    batch_num += 1
                    batch_used = 0

        total_batches = max((p.suggested_batch_number for p in plan_items), default=0)
        return QuotePlanResponse(
            execution_mode="DECLARATIVE_PLAN_ONLY",
            max_calls_per_batch=max_calls_per_batch,
            quote_ttl_hours=self.cfg.quote_ttl_hours,
            total_pending_calls=len(plan_items),
            total_batches=total_batches,
            items=plan_items,
            excluded_watchlist_products=excluded,
        )

    def _build_watchlist_item(self, conn, row, now_utc: datetime) -> WatchlistItemResponse:
        product_id = int(row["product_id"])
        product_type: Literal["SIMPLE", "VARIABLE"] = row["product_type"]
        target_variant_id: int | None = int(row["target_variant_id"]) if row["target_variant_id"] is not None else None

        # Último run donde apareció este producto
        latest_run_row = conn.execute(
            """
            SELECT run_id, captured_at_utc
            FROM stock_snapshots
            WHERE product_id = ?
            ORDER BY snapshot_id DESC
            LIMIT 1
            """,
            (product_id,),
        ).fetchone()
        source_run_id = str(latest_run_row["run_id"]) if latest_run_row else None
        observed_at_utc = str(latest_run_row["captured_at_utc"]) if latest_run_row else None

        observed_product_stock_qty: int | None = None
        observed_target_variant_stock_qty: int | None = None
        evaluated_variant_id: int | None = None
        variant_selection_mode: VariantSelectionMode
        availability_status: WatchlistAvailabilityStatus
        block_reason: QuoteBlockReason | None = None

        if product_type == "SIMPLE":
            variant_selection_mode = "NOT_APPLICABLE_SIMPLE"
            if source_run_id is None:
                availability_status = "UNKNOWN_STOCK"
                block_reason = "UNKNOWN_STOCK"
            else:
                s_row = conn.execute(
                    """
                    SELECT stock_qty FROM stock_snapshots
                    WHERE product_id = ? AND variant_id IS NULL AND run_id = ?
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    (product_id, source_run_id),
                ).fetchone()
                if s_row is None or s_row["stock_qty"] is None:
                    availability_status = "UNKNOWN_STOCK"
                    block_reason = "UNKNOWN_STOCK"
                else:
                    observed_product_stock_qty = int(s_row["stock_qty"])
                    if observed_product_stock_qty == 0:
                        availability_status = "FULL_PRODUCT_OOS"
                        block_reason = "FULL_PRODUCT_OOS"
                    elif observed_product_stock_qty < self.cfg.min_stock_threshold:
                        availability_status = "IN_STOCK"
                        block_reason = "LOW_STOCK_BELOW_20"
                    else:
                        availability_status = "IN_STOCK"
        else:
            # VARIABLE: distinguir exactamente los 5 estados sin sustitución silenciosa
            active_variants_rows = conn.execute(
                "SELECT variant_id FROM product_variants WHERE product_id = ? AND is_active = 1 ORDER BY variant_id ASC",
                (product_id,),
            ).fetchall()
            active_variant_ids = {int(r["variant_id"]) for r in active_variants_rows}

            latest_var_rows = (
                conn.execute(
                    """
                    SELECT ss.variant_id, ss.stock_qty
                    FROM stock_snapshots ss
                    JOIN product_variants pv ON pv.variant_id = ss.variant_id
                    WHERE ss.product_id = ? AND ss.run_id = ? AND pv.is_active = 1
                    ORDER BY ss.variant_id ASC
                    """,
                    (product_id, source_run_id),
                ).fetchall()
                if source_run_id is not None
                else []
            )
            var_stock_map = {int(r["variant_id"]): int(r["stock_qty"]) for r in latest_var_rows if r["stock_qty"] is not None}

            if var_stock_map:
                observed_product_stock_qty = sum(var_stock_map.values())

            if target_variant_id is not None:
                variant_selection_mode = "USER_PINNED"
                evaluated_variant_id = target_variant_id
                if target_variant_id not in var_stock_map:
                    # NUNCA sustituir silenciosamente una variante USER_PINNED
                    observed_target_variant_stock_qty = None
                    availability_status = "PINNED_VARIANT_UNOBSERVED"
                    block_reason = "PINNED_VARIANT_UNOBSERVED"
                else:
                    observed_target_variant_stock_qty = var_stock_map[target_variant_id]
                    if observed_product_stock_qty == 0:
                        availability_status = "FULL_PRODUCT_OOS"
                        block_reason = "FULL_PRODUCT_OOS"
                    elif observed_target_variant_stock_qty == 0:
                        availability_status = "TARGET_VARIANT_OOS"
                        block_reason = "TARGET_VARIANT_OOS"
                    else:
                        has_any_oos = any(qty == 0 for qty in var_stock_map.values())
                        availability_status = "PARTIAL_VARIANT_OOS" if has_any_oos else "IN_STOCK"
                        if observed_product_stock_qty is None:
                            block_reason = "UNKNOWN_STOCK"
                        elif observed_product_stock_qty < self.cfg.min_stock_threshold:
                            block_reason = "LOW_STOCK_BELOW_20"
            else:
                if not active_variant_ids:
                    variant_selection_mode = "NO_ACTIVE_VARIANT"
                    availability_status = "NO_ACTIVE_VARIANT_FOR_VARIABLE"
                    block_reason = "NO_ACTIVE_VARIANT_FOR_VARIABLE"
                elif not var_stock_map:
                    variant_selection_mode = "NO_ACTIVE_VARIANT"
                    availability_status = "UNKNOWN_STOCK"
                    block_reason = "UNKNOWN_STOCK"
                elif observed_product_stock_qty == 0:
                    # Existen variantes activas observadas, pero todas en stock 0 -> FULL_PRODUCT_OOS
                    variant_selection_mode = "NO_ACTIVE_VARIANT"
                    availability_status = "FULL_PRODUCT_OOS"
                    block_reason = "FULL_PRODUCT_OOS"
                else:
                    # Seleccionar deterministamente la variante activa con mayor stock (desempate variant_id ASC)
                    best_vid, best_qty = sorted(
                        [(vid, qty) for vid, qty in var_stock_map.items() if qty > 0],
                        key=lambda pair: (-pair[1], pair[0]),
                    )[0]
                    variant_selection_mode = "AUTO_HIGHEST_STOCK"
                    evaluated_variant_id = best_vid
                    observed_target_variant_stock_qty = best_qty
                    has_any_oos = any(qty == 0 for qty in var_stock_map.values())
                    availability_status = "PARTIAL_VARIANT_OOS" if has_any_oos else "IN_STOCK"
                    if observed_product_stock_qty < self.cfg.min_stock_threshold:
                        block_reason = "LOW_STOCK_BELOW_20"

        # Cobertura independiente por destino (Quito 802 y Guayaquil 732) con TTL y validación de timestamp
        if availability_status == "PINNED_VARIANT_UNOBSERVED":
            quito_status: DestinationQuoteStatus = "PINNED_VARIANT_UNOBSERVED"
            gye_status: DestinationQuoteStatus = "PINNED_VARIANT_UNOBSERVED"
        else:
            quito_status = self._evaluate_destination_quote(
                conn, product_id, product_type, evaluated_variant_id, QUITO_CITY_ID, now_utc
            )
            gye_status = self._evaluate_destination_quote(
                conn, product_id, product_type, evaluated_variant_id, GUAYAQUIL_CITY_ID, now_utc
            )

        quote_planning_blocked = block_reason is not None
        needs_shipping_quote = (not quote_planning_blocked) and (
            quito_status != "OBSERVED" or gye_status != "OBSERVED"
        )

        # Referencia financiera solo lectura desde scoring.py congelado
        (
            comp_stock,
            comp_avail,
            supplier_price,
            suggested_price,
            _,
            _,
            _,
            signals,
        ) = self.scoring._load_latest_inventory(conn, product_id, product_type)
        worst_ship, ship_src = self.scoring._load_worst_case_shipping(conn, product_id)
        proj_price = suggested_price if suggested_price is not None else supplier_price
        fin = calculate_cod_unit_economics(
            projected_sale_price_usd=proj_price,
            supplier_price_usd=supplier_price,
            worst_case_shipping_usd=worst_ship,
            shipping_source=ship_src,
            return_rate=self.cfg.default_return_rate,
            return_shipping_multiplier=self.cfg.default_return_shipping_multiplier,
            cod_fees_usd=self.cfg.default_cod_fees_usd,
            estimated_cpa_usd=self.cfg.default_estimated_cpa_usd,
        )
        gk = evaluate_gatekeeper(
            financials=fin,
            computed_total_stock=comp_stock,
            availability_status=comp_avail,
            cfg=self.cfg,
        )
        score = compute_dropi_score_v1(
            gatekeeper=gk,
            financials=fin,
            computed_total_stock=comp_stock,
            availability_status=comp_avail,
            has_decrease_signal=("INVENTORY_DECREASE_SIGNAL" in signals),
        )

        return WatchlistItemResponse(
            product_id=product_id,
            name=str(row["name"]),
            product_type=product_type,
            priority=row["priority"],
            watch_reason=row["watch_reason"],
            target_variant_id=target_variant_id,
            observed_product_stock_qty=observed_product_stock_qty,
            observed_target_variant_stock_qty=observed_target_variant_stock_qty,
            evaluated_variant_id=evaluated_variant_id,
            variant_selection_mode=variant_selection_mode,
            availability_status=availability_status,
            observed_at_utc=observed_at_utc,
            source_run_id=source_run_id,
            quito_802=quito_status,
            guayaquil_732=gye_status,
            needs_shipping_quote=needs_shipping_quote,
            quote_planning_blocked=quote_planning_blocked,
            quote_planning_block_reason=block_reason,
            gatekeeper_passed=gk.passed,
            dropi_score_v1=score,
            projected_sale_price_usd=fin.projected_sale_price_usd,
            supplier_price_usd=fin.supplier_price_usd,
            pre_ad_contribution_usd=fin.pre_ad_contribution_usd,
            research_links=build_ecuador_research_links(str(row["name"])),
            created_at_utc=str(row["created_at_utc"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )

    def _evaluate_destination_quote(
        self,
        conn,
        product_id: int,
        product_type: Literal["SIMPLE", "VARIABLE"],
        evaluated_variant_id: int | None,
        city_id: int,
        now_utc: datetime,
    ) -> DestinationQuoteStatus:
        """Evalúa validez de cotización COD para un destino (producto, variante, coste > 0 y TTL/clock skew)."""
        if product_type == "SIMPLE":
            rows = conn.execute(
                """
                SELECT sq.shipping_cost_usd, sq.captured_at_utc
                FROM shipping_quotes sq
                LEFT JOIN shipping_quote_variants sqv ON sqv.quote_id = sq.quote_id
                WHERE sq.product_id = ?
                  AND sq.city_id = ?
                  AND sq.cash_on_delivery = 1
                  AND sqv.quote_id IS NULL
                ORDER BY sq.quote_id DESC
                """,
                (product_id, city_id),
            ).fetchall()
            if not rows:
                return "UNKNOWN"
            return self._classify_quote_rows(rows, now_utc)

        # VARIABLE: buscar primero cotizaciones atribuidas exactamente a evaluated_variant_id
        if evaluated_variant_id is None:
            return "UNKNOWN"

        var_rows = conn.execute(
            """
            SELECT sq.shipping_cost_usd, sq.captured_at_utc
            FROM shipping_quotes sq
            JOIN shipping_quote_variants sqv ON sqv.quote_id = sq.quote_id
            WHERE sq.product_id = ?
              AND sq.city_id = ?
              AND sq.cash_on_delivery = 1
              AND sqv.variant_id = ?
            ORDER BY sq.quote_id DESC
            """,
            (product_id, city_id, evaluated_variant_id),
        ).fetchall()
        if var_rows:
            return self._classify_quote_rows(var_rows, now_utc)

        # Verificar si existen cotizaciones legacy sin atribución de variante -> VARIANT_UNATTRIBUTED
        unattributed = conn.execute(
            """
            SELECT 1
            FROM shipping_quotes sq
            LEFT JOIN shipping_quote_variants sqv ON sqv.quote_id = sq.quote_id
            WHERE sq.product_id = ?
              AND sq.city_id = ?
              AND sq.cash_on_delivery = 1
              AND sqv.quote_id IS NULL
            LIMIT 1
            """,
            (product_id, city_id),
        ).fetchone()
        if unattributed is not None:
            return "VARIANT_UNATTRIBUTED"
        return "UNKNOWN"

    def _classify_quote_rows(self, rows, now_utc: datetime) -> DestinationQuoteStatus:
        ttl_delta = timedelta(hours=self.cfg.quote_ttl_hours)
        skew_delta = timedelta(seconds=self.cfg.clock_skew_tolerance_seconds)

        saw_expired = False
        saw_future = False
        saw_unverifiable = False

        for r in rows:
            try:
                cost = Decimal(str(r["shipping_cost_usd"]))
            except (InvalidOperation, TypeError):
                continue
            if cost <= Decimal("0"):
                continue

            ts = _parse_utc_timestamp(r["captured_at_utc"])
            if ts is None:
                saw_unverifiable = True
                continue
            if ts > (now_utc + skew_delta):
                saw_future = True
                continue
            if (now_utc - ts) > ttl_delta:
                saw_expired = True
                continue
            return "OBSERVED"

        if saw_future:
            return "FUTURE_TIMESTAMP"
        if saw_unverifiable:
            return "UNVERIFIABLE_TIMESTAMP"
        if saw_expired:
            return "EXPIRED"
        return "UNKNOWN"
