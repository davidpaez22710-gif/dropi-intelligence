from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from app.schemas.cod_simulator import (
    CodSensitivityRequest,
    CodSensitivityResponse,
    CodStressMatrixRow,
)

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")

STRESS_RETURN_RATES: tuple[Decimal, ...] = (
    Decimal("0.15"),
    Decimal("0.25"),
    Decimal("0.35"),
    Decimal("0.45"),
)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _eval_at_return_rate(
    *,
    total_sale_price_usd: Decimal,
    delivered_gross_margin: Decimal,
    shipping_cost_usd: Decimal,
    return_shipping_cost_usd: Decimal,
    target_cpa_usd: Decimal,
    return_rate: Decimal,
) -> CodStressMatrixRow:
    """Fórmula alineada 100% con scoring.py:
    E[MC_pre-pauta](r) = (1 - r)*(P_total - C_unit*U - K_COD) - F_COD - r*F_dev
    E[pi](r) = E[MC_pre-pauta](r) - CPA
    """
    delivery_rate = ONE - return_rate
    pre_ad = (
        delivery_rate * delivered_gross_margin
        - shipping_cost_usd
        - (return_rate * return_shipping_cost_usd)
    )
    pre_ad_q = _q2(pre_ad)
    net_profit_q = _q2(pre_ad - target_cpa_usd)
    margin_pct = _q2((net_profit_q / total_sale_price_usd) * HUNDRED)
    max_cpa_q = _q2(max(ZERO, pre_ad))

    return CodStressMatrixRow(
        return_rate=_q4(return_rate),
        return_rate_pct=_q2(return_rate * HUNDRED),
        delivery_rate_pct=_q2(delivery_rate * HUNDRED),
        pre_ad_contribution_usd=pre_ad_q,
        expected_net_profit_usd=net_profit_q,
        expected_net_margin_pct=margin_pct,
        max_cpa_usd=max_cpa_q,
        is_viable=(net_profit_q > ZERO),
    )


def simulate_cod_sensitivity(req: CodSensitivityRequest) -> CodSensitivityResponse:
    """Servicio puro sin estado de sensibilidad COD (100% Decimal, cero SQLite)."""
    units = Decimal(req.units_per_order)
    total_supplier_cost = _q2(req.unit_supplier_cost_usd * units)
    return_shipping = (
        _q2(req.return_shipping_cost_usd)
        if req.return_shipping_cost_usd is not None
        else _q2(req.shipping_cost_usd)
    )
    shipping_q = _q2(req.shipping_cost_usd)
    sale_q = _q2(req.total_sale_price_usd)
    cod_fee_q = _q2(req.cod_fee_usd)
    cpa_q = _q2(req.target_cpa_usd)

    delivered_gross_margin = sale_q - total_supplier_cost - cod_fee_q

    base_row = _eval_at_return_rate(
        total_sale_price_usd=sale_q,
        delivered_gross_margin=delivered_gross_margin,
        shipping_cost_usd=shipping_q,
        return_shipping_cost_usd=return_shipping,
        target_cpa_usd=cpa_q,
        return_rate=req.return_rate,
    )

    # Tasa límite de devolución (break-even return rate):
    # (1 - r)*M - F_COD - r*F_dev - CPA = 0  =>  r_max = (M - F_COD - CPA) / (M + F_dev)
    numerator = delivered_gross_margin - shipping_q - cpa_q
    denominator = delivered_gross_margin + return_shipping
    if numerator <= ZERO or denominator <= ZERO:
        max_return_rate_pct = _q2(ZERO)
    else:
        raw_r_max = numerator / denominator
        clamped_r_max = min(ONE, max(ZERO, raw_r_max))
        max_return_rate_pct = _q2(clamped_r_max * HUNDRED)

    if base_row.expected_net_profit_usd > ZERO:
        viability_status = "VIABLE"
    elif base_row.expected_net_profit_usd == ZERO:
        viability_status = "BREAK_EVEN"
    else:
        viability_status = "UNVIABLE"

    stress_matrix = [
        _eval_at_return_rate(
            total_sale_price_usd=sale_q,
            delivered_gross_margin=delivered_gross_margin,
            shipping_cost_usd=shipping_q,
            return_shipping_cost_usd=return_shipping,
            target_cpa_usd=cpa_q,
            return_rate=r,
        )
        for r in STRESS_RETURN_RATES
    ]

    return CodSensitivityResponse(
        units_per_order=req.units_per_order,
        total_sale_price_usd=sale_q,
        unit_supplier_cost_usd=_q2(req.unit_supplier_cost_usd),
        total_supplier_cost_usd=total_supplier_cost,
        shipping_cost_usd=shipping_q,
        return_shipping_cost_usd=return_shipping,
        cod_fee_usd=cod_fee_q,
        target_cpa_usd=cpa_q,
        return_rate=base_row.return_rate,
        return_rate_pct=base_row.return_rate_pct,
        delivery_rate_pct=base_row.delivery_rate_pct,
        delivered_gross_margin_usd=_q2(delivered_gross_margin),
        pre_ad_contribution_usd=base_row.pre_ad_contribution_usd,
        expected_net_profit_usd=base_row.expected_net_profit_usd,
        expected_net_margin_pct=base_row.expected_net_margin_pct,
        max_cpa_usd=base_row.max_cpa_usd,
        max_return_rate_pct=max_return_rate_pct,
        is_viable=base_row.is_viable,
        viability_status=viability_status,
        stress_matrix=stress_matrix,
    )
