from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal
from app.config import Settings, settings as default_settings
from app.db.database import Database
from app.schemas.radar import (
    CodFinancialBreakdown,
    GatekeeperResult,
    OpportunityItem,
    RadarOpportunitiesResponse,
    VariantStockAlert,
)

QUITO_CITY_ID = 802
GUAYAQUIL_CITY_ID = 732

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
ZERO = Decimal("0")
ONE = Decimal("1")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q4(value: Decimal) -> Decimal:
    return value.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def calculate_cod_unit_economics(
    *,
    projected_sale_price_usd: Decimal,
    supplier_price_usd: Decimal,
    worst_case_shipping_usd: Decimal | None,
    shipping_source: Literal["OBSERVED_QUITO_GYE", "OBSERVED_SINGLE_CITY", "UNKNOWN"],
    return_rate: Decimal,
    return_shipping_multiplier: Decimal,
    cod_fees_usd: Decimal,
    estimated_cpa_usd: Decimal,
) -> CodFinancialBreakdown:
    """Calcula Unit Economics COD en USD con aritmética Decimal exacta.

    Si worst_case_shipping_usd es None (UNKNOWN), NO asume flete $0.00: devuelve None
    en las métricas dependientes del transporte para evitar márgenes ficticios.
    """
    if worst_case_shipping_usd is None or shipping_source == "UNKNOWN":
        return CodFinancialBreakdown(
            currency="USD",
            projected_sale_price_usd=_q2(projected_sale_price_usd),
            supplier_price_usd=_q2(supplier_price_usd),
            worst_case_shipping_usd=None,
            shipping_source="UNKNOWN",
            return_rate=_q4(return_rate),
            return_shipping_usd=None,
            cod_fees_usd=_q2(cod_fees_usd),
            estimated_cpa_usd=_q2(estimated_cpa_usd),
            pre_ad_contribution_usd=None,
            expected_net_profit_usd=None,
            expected_net_margin_ratio=None,
            max_tolerable_cpa_usd=None,
        )

    delivery_rate = ONE - return_rate
    return_shipping_usd = _q2(worst_case_shipping_usd * return_shipping_multiplier)

    # E[MC_pre-pauta] = (1 - r)*(P - C_prov - K_COD) - F_COD - r*F_dev
    pre_ad_contribution = (
        delivery_rate * (projected_sale_price_usd - supplier_price_usd - cod_fees_usd)
        - worst_case_shipping_usd
        - (return_rate * return_shipping_usd)
    )
    pre_ad_contribution_q = _q2(pre_ad_contribution)

    expected_net_profit_q = _q2(pre_ad_contribution - estimated_cpa_usd)

    if projected_sale_price_usd > ZERO:
        net_margin_ratio = _q4(expected_net_profit_q / projected_sale_price_usd)
    else:
        net_margin_ratio = ZERO

    max_tolerable_cpa = _q2(max(ZERO, pre_ad_contribution))

    return CodFinancialBreakdown(
        currency="USD",
        projected_sale_price_usd=_q2(projected_sale_price_usd),
        supplier_price_usd=_q2(supplier_price_usd),
        worst_case_shipping_usd=_q2(worst_case_shipping_usd),
        shipping_source=shipping_source,
        return_rate=_q4(return_rate),
        return_shipping_usd=return_shipping_usd,
        cod_fees_usd=_q2(cod_fees_usd),
        estimated_cpa_usd=_q2(estimated_cpa_usd),
        pre_ad_contribution_usd=pre_ad_contribution_q,
        expected_net_profit_usd=expected_net_profit_q,
        expected_net_margin_ratio=net_margin_ratio,
        max_tolerable_cpa_usd=max_tolerable_cpa,
    )


def evaluate_gatekeeper(
    *,
    financials: CodFinancialBreakdown,
    computed_total_stock: int,
    availability_status: Literal["IN_STOCK", "PARTIAL_VARIANT_OOS", "FULL_PRODUCT_OOS"],
    cfg: Settings,
) -> GatekeeperResult:
    """Evalúa compuertas obligatorias de veto (Hard Gatekeeper)."""
    reasons: list[str] = []

    if availability_status == "FULL_PRODUCT_OOS":
        reasons.append("FULL_PRODUCT_OOS: producto completamente agotado.")
    elif computed_total_stock < cfg.min_stock_threshold:
        reasons.append(
            f"LOW_STOCK: stock operativo ({computed_total_stock}) menor al mínimo ({cfg.min_stock_threshold})."
        )

    if financials.shipping_source == "UNKNOWN" or financials.worst_case_shipping_usd is None:
        reasons.append("UNKNOWN_SHIPPING: falta cotización real de transporte COD.")
    else:
        if (
            financials.pre_ad_contribution_usd is None
            or financials.pre_ad_contribution_usd <= cfg.min_pre_ad_contribution_usd
        ):
            reasons.append(
                f"INSUFFICIENT_PRE_AD_CONTRIBUTION: margen pre-pauta "
                f"(${financials.pre_ad_contribution_usd} USD) <= umbral (${cfg.min_pre_ad_contribution_usd} USD)."
            )

        if financials.expected_net_profit_usd is None or financials.expected_net_profit_usd <= ZERO:
            reasons.append(
                f"NEGATIVE_OR_ZERO_NET_PROFIT: beneficio neto esperado (${financials.expected_net_profit_usd} USD) <= $0."
            )

        if (
            financials.expected_net_margin_ratio is None
            or financials.expected_net_margin_ratio < cfg.min_net_margin_ratio
        ):
            reasons.append(
                f"INSUFFICIENT_NET_MARGIN: margen neto ({financials.expected_net_margin_ratio * 100:.2f}%) "
                f"< mínimo ({cfg.min_net_margin_ratio * 100:.2f}%)."
            )

    return GatekeeperResult(passed=len(reasons) == 0, rejection_reasons=reasons)


def compute_dropi_score_v1(
    *,
    gatekeeper: GatekeeperResult,
    financials: CodFinancialBreakdown,
    computed_total_stock: int,
    availability_status: Literal["IN_STOCK", "PARTIAL_VARIANT_OOS", "FULL_PRODUCT_OOS"],
    has_decrease_signal: bool,
) -> Decimal:
    """Hipótesis inicial DROPI-SCORE v1.0 (0-100). Sin autoajuste automático."""
    if not gatekeeper.passed or financials.expected_net_margin_ratio is None:
        return _q2(ZERO)

    # 1. Salud financiera (0-100) basada en margen neto sobre venta (tope 35% = 100 pts)
    margin_score = min(Decimal("100"), max(ZERO, (financials.expected_net_margin_ratio / Decimal("0.35")) * Decimal("100")))

    # 2. Disponibilidad de stock (0-100, tope 150 unidades = 100 pts)
    stock_score = min(Decimal("100"), (Decimal(computed_total_stock) / Decimal("150")) * Decimal("100"))

    # 3. Señal de movimiento de inventario (conservadora, nunca asumida como venta confirmada)
    demand_signal_score = Decimal("70") if has_decrease_signal else Decimal("45")

    # 4. Riesgo operativo COD inverso (penaliza agotamiento parcial de variantes)
    operational_score = Decimal("60") if availability_status == "PARTIAL_VARIANT_OOS" else Decimal("85")

    # Pesos hipótesis inicial v1.0 (suma = 1.00)
    raw = (
        Decimal("0.40") * margin_score
        + Decimal("0.25") * demand_signal_score
        + Decimal("0.20") * stock_score
        + Decimal("0.15") * operational_score
    )
    return _q2(min(Decimal("100"), max(ZERO, raw)))


class ScoringService:
    """Evalúa oportunidades desde SQLite aplicando Unit Economics COD y Hard Gatekeeper."""

    def __init__(self, db: Database, cfg: Settings = default_settings) -> None:
        self.db = db
        self.cfg = cfg

    def evaluate_opportunities(
        self,
        *,
        include_rejected: bool = False,
        return_rate: Decimal | None = None,
        estimated_cpa_usd: Decimal | None = None,
        cod_fees_usd: Decimal | None = None,
        projected_price_override_usd: Decimal | None = None,
        rejection_reason: str | None = None,
        search: str | None = None,
        sort_by: Literal["score", "net_margin", "net_profit", "stock", "suggested_price"] = "score",
        sort_dir: Literal["desc", "asc"] = "desc",
    ) -> RadarOpportunitiesResponse:
        r_rate = return_rate if return_rate is not None else self.cfg.default_return_rate
        cpa = estimated_cpa_usd if estimated_cpa_usd is not None else self.cfg.default_estimated_cpa_usd
        fees = cod_fees_usd if cod_fees_usd is not None else self.cfg.default_cod_fees_usd

        items: list[OpportunityItem] = []

        with self.db.connection() as conn:
            products = conn.execute(
                """
                SELECT product_id, name, product_type, supplier_id
                FROM products
                ORDER BY product_id ASC
                """
            ).fetchall()

            for prod in products:
                product_id = int(prod["product_id"])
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
                ) = self._load_latest_inventory(conn, product_id, product_type)

                worst_case_shipping, shipping_source = self._load_worst_case_shipping(conn, product_id)

                projected_price = (
                    projected_price_override_usd
                    if projected_price_override_usd is not None
                    else (suggested_price if suggested_price is not None else supplier_price)
                )

                financials = calculate_cod_unit_economics(
                    projected_sale_price_usd=projected_price,
                    supplier_price_usd=supplier_price,
                    worst_case_shipping_usd=worst_case_shipping,
                    shipping_source=shipping_source,
                    return_rate=r_rate,
                    return_shipping_multiplier=self.cfg.default_return_shipping_multiplier,
                    cod_fees_usd=fees,
                    estimated_cpa_usd=cpa,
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

                items.append(
                    OpportunityItem(
                        product_id=product_id,
                        name=prod["name"],
                        product_type=product_type,
                        supplier_id=prod["supplier_id"],
                        supplier_name="UNKNOWN",
                        warehouse_id="UNKNOWN",
                        origin_city="UNKNOWN",
                        availability_status=availability_status,
                        computed_total_stock=computed_total_stock,
                        active_variants_count=active_variants_count,
                        total_variants_count=total_variants_count,
                        oos_variants_alerts=oos_alerts,
                        inventory_signals=sorted(set(signals)),
                        financials=financials,
                        gatekeeper=gatekeeper,
                        dropi_score_v1=score,
                        same_warehouse_bundles_enabled=self.cfg.enable_same_warehouse_bundles,
                    )
                )

        passed_items = [item for item in items if item.gatekeeper.passed]
        # Si se filtra por motivo de descarte, incluir rechazados automáticamente
        if rejection_reason:
            reason_code = rejection_reason.strip().upper()
            selected = [
                item
                for item in items
                if (not item.gatekeeper.passed)
                and any(r.split(":")[0].strip().upper() == reason_code for r in item.gatekeeper.rejection_reasons)
            ]
        else:
            selected = items if include_rejected else passed_items

        if search:
            q = search.strip().lower()
            selected = [
                item
                for item in selected
                if q in item.name.lower() or q in str(item.product_id)
            ]

        reverse = sort_dir == "desc"
        missing_sentinel = Decimal("-999999")
        if sort_by == "net_margin":
            selected.sort(
                key=lambda x: (
                    x.financials.expected_net_margin_ratio is not None,
                    x.financials.expected_net_margin_ratio
                    if x.financials.expected_net_margin_ratio is not None
                    else missing_sentinel,
                    x.dropi_score_v1,
                ),
                reverse=reverse,
            )
        elif sort_by == "net_profit":
            selected.sort(
                key=lambda x: (
                    x.financials.expected_net_profit_usd is not None,
                    x.financials.expected_net_profit_usd
                    if x.financials.expected_net_profit_usd is not None
                    else missing_sentinel,
                    x.dropi_score_v1,
                ),
                reverse=reverse,
            )
        elif sort_by == "stock":
            selected.sort(
                key=lambda x: (x.computed_total_stock, x.dropi_score_v1),
                reverse=reverse,
            )
        elif sort_by == "suggested_price":
            selected.sort(
                key=lambda x: (x.financials.projected_sale_price_usd, x.dropi_score_v1),
                reverse=reverse,
            )
        else:
            selected.sort(
                key=lambda x: (
                    x.gatekeeper.passed,
                    x.dropi_score_v1,
                    x.financials.expected_net_profit_usd
                    if x.financials.expected_net_profit_usd is not None
                    else missing_sentinel,
                ),
                reverse=reverse,
            )

        return RadarOpportunitiesResponse(
            total_evaluated=len(items),
            total_passed_gatekeeper=len(passed_items),
            include_rejected=include_rejected or bool(rejection_reason),
            opportunities=selected,
        )

    def _load_latest_inventory(
        self,
        conn,
        product_id: int,
        product_type: Literal["SIMPLE", "VARIABLE"],
    ):
        if product_type == "SIMPLE":
            row = conn.execute(
                """
                SELECT sale_price_usd, suggested_price_usd, stock_qty, inventory_signal
                FROM stock_snapshots
                WHERE product_id = ? AND variant_id IS NULL
                ORDER BY snapshot_id DESC
                LIMIT 1
                """,
                (product_id,),
            ).fetchone()
            if row is None:
                return 0, "FULL_PRODUCT_OOS", ZERO, None, None, None, [], []
            stock_qty = int(row["stock_qty"])
            status: Literal["IN_STOCK", "PARTIAL_VARIANT_OOS", "FULL_PRODUCT_OOS"] = (
                "IN_STOCK" if stock_qty > 0 else "FULL_PRODUCT_OOS"
            )
            supplier_price = Decimal(row["sale_price_usd"])
            suggested = Decimal(row["suggested_price_usd"]) if row["suggested_price_usd"] is not None else None
            return stock_qty, status, supplier_price, suggested, None, None, [], [row["inventory_signal"]]

        # VARIABLE: obtener último snapshot por cada variante
        rows = conn.execute(
            """
            SELECT pv.variant_id, pv.sku, pv.attributes_json,
                   ss.sale_price_usd, ss.suggested_price_usd, ss.stock_qty,
                   ss.delta_stock, ss.inventory_signal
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

        if not rows:
            return 0, "FULL_PRODUCT_OOS", ZERO, None, 0, 0, [], []

        total_stock = 0
        active_variants = 0
        oos_alerts: list[VariantStockAlert] = []
        signals: list[str] = []
        supplier_prices: list[Decimal] = []
        suggested_prices: list[Decimal] = []

        for r in rows:
            qty = int(r["stock_qty"])
            total_stock += qty
            signals.append(r["inventory_signal"])
            supplier_prices.append(Decimal(r["sale_price_usd"]))
            if r["suggested_price_usd"] is not None:
                suggested_prices.append(Decimal(r["suggested_price_usd"]))

            if qty > 0:
                active_variants += 1
            else:
                oos_alerts.append(
                    VariantStockAlert(
                        variant_id=int(r["variant_id"]),
                        sku=r["sku"],
                        attributes=json.loads(r["attributes_json"]),
                        stock_qty=qty,
                        is_oos=True,
                        delta_stock=r["delta_stock"],
                        inventory_signal=r["inventory_signal"],
                    )
                )

        total_variants = len(rows)
        if total_stock == 0:
            status = "FULL_PRODUCT_OOS"
        elif len(oos_alerts) > 0:
            status = "PARTIAL_VARIANT_OOS"
        else:
            status = "IN_STOCK"

        # Precio proveedor conservador (máximo entre variantes) y precio sugerido mínimo
        supplier_price = max(supplier_prices)
        suggested_price = min(suggested_prices) if suggested_prices else None
        return (
            total_stock,
            status,
            supplier_price,
            suggested_price,
            active_variants,
            total_variants,
            oos_alerts,
            signals,
        )

    def _load_worst_case_shipping(
        self,
        conn,
        product_id: int,
    ) -> tuple[Decimal | None, Literal["OBSERVED_QUITO_GYE", "OBSERVED_SINGLE_CITY", "UNKNOWN"]]:
        """Calcula peor caso COD entre Quito (802) y Guayaquil (732) tomando la transportadora más económica por ciudad."""
        rows = conn.execute(
            """
            SELECT city_id, shipping_cost_usd
            FROM shipping_quotes
            WHERE product_id = ?
              AND cash_on_delivery = 1
              AND city_id IN (?, ?)
              AND run_id = (
                  SELECT run_id
                  FROM shipping_quotes
                  WHERE product_id = ? AND cash_on_delivery = 1 AND city_id IN (?, ?)
                  ORDER BY quote_id DESC
                  LIMIT 1
              )
            """,
            (product_id, QUITO_CITY_ID, GUAYAQUIL_CITY_ID, product_id, QUITO_CITY_ID, GUAYAQUIL_CITY_ID),
        ).fetchall()

        if not rows:
            # Respaldo: revisar si existen cotizaciones recientes en distintos run_id para 802 y 732
            city_mins: dict[int, Decimal] = {}
            for cid in (QUITO_CITY_ID, GUAYAQUIL_CITY_ID):
                c_rows = conn.execute(
                    """
                    SELECT shipping_cost_usd
                    FROM shipping_quotes
                    WHERE product_id = ? AND cash_on_delivery = 1 AND city_id = ?
                      AND run_id = (
                          SELECT run_id FROM shipping_quotes
                          WHERE product_id = ? AND cash_on_delivery = 1 AND city_id = ?
                          ORDER BY quote_id DESC LIMIT 1
                      )
                    """,
                    (product_id, cid, product_id, cid),
                ).fetchall()
                if c_rows:
                    city_mins[cid] = min(Decimal(r["shipping_cost_usd"]) for r in c_rows)
        else:
            by_city: dict[int, list[Decimal]] = {}
            for r in rows:
                by_city.setdefault(int(r["city_id"]), []).append(Decimal(r["shipping_cost_usd"]))
            city_mins = {cid: min(costs) for cid, costs in by_city.items()}
            # Completar si la otra ciudad llegó en un run distinto
            for cid in (QUITO_CITY_ID, GUAYAQUIL_CITY_ID):
                if cid not in city_mins:
                    c_rows = conn.execute(
                        """
                        SELECT shipping_cost_usd
                        FROM shipping_quotes
                        WHERE product_id = ? AND cash_on_delivery = 1 AND city_id = ?
                          AND run_id = (
                              SELECT run_id FROM shipping_quotes
                              WHERE product_id = ? AND cash_on_delivery = 1 AND city_id = ?
                              ORDER BY quote_id DESC LIMIT 1
                          )
                        """,
                        (product_id, cid, product_id, cid),
                    ).fetchall()
                    if c_rows:
                        city_mins[cid] = min(Decimal(r["shipping_cost_usd"]) for r in c_rows)

        if not city_mins:
            return None, "UNKNOWN"
        if QUITO_CITY_ID in city_mins and GUAYAQUIL_CITY_ID in city_mins:
            return max(city_mins[QUITO_CITY_ID], city_mins[GUAYAQUIL_CITY_ID]), "OBSERVED_QUITO_GYE"
        return max(city_mins.values()), "OBSERVED_SINGLE_CITY"
