from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _parse_finite_decimal(v: object, field_name: str) -> Decimal:
    if isinstance(v, bool):
        raise ValueError(f"{field_name} no puede ser booleano.")
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} debe ser un número decimal válido.") from exc
    if not d.is_finite():
        raise ValueError(f"{field_name} debe ser finito.")
    return d


class CodSensitivityRequest(BaseModel):
    """Entrada determinista para el Simulador de Sensibilidad COD (sin estado, cero SQLite)."""

    model_config = ConfigDict(extra="forbid")

    units_per_order: int = Field(default=1, ge=1, le=10)
    total_sale_price_usd: Decimal
    unit_supplier_cost_usd: Decimal
    shipping_cost_usd: Decimal
    return_shipping_cost_usd: Decimal | None = None
    cod_fee_usd: Decimal = Decimal("0.50")
    target_cpa_usd: Decimal = Decimal("6.00")
    return_rate: Decimal = Decimal("0.20")

    @field_validator("total_sale_price_usd", mode="before")
    @classmethod
    def _validate_sale_price(cls, v: object) -> Decimal:
        d = _parse_finite_decimal(v, "total_sale_price_usd")
        if d <= Decimal("0"):
            raise ValueError("total_sale_price_usd debe ser estrictamente mayor que 0.")
        return d

    @field_validator(
        "unit_supplier_cost_usd",
        "shipping_cost_usd",
        "cod_fee_usd",
        "target_cpa_usd",
        mode="before",
    )
    @classmethod
    def _validate_non_negative(cls, v: object) -> Decimal:
        d = _parse_finite_decimal(v, "monto_usd")
        if d < Decimal("0"):
            raise ValueError("Los costos y el CPA no pueden ser negativos.")
        return d

    @field_validator("return_shipping_cost_usd", mode="before")
    @classmethod
    def _validate_return_shipping(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        d = _parse_finite_decimal(v, "return_shipping_cost_usd")
        if d < Decimal("0"):
            raise ValueError("return_shipping_cost_usd no puede ser negativo.")
        return d

    @field_validator("return_rate", mode="before")
    @classmethod
    def _validate_return_rate(cls, v: object) -> Decimal:
        d = _parse_finite_decimal(v, "return_rate")
        if d < Decimal("0") or d > Decimal("0.95"):
            raise ValueError("return_rate debe estar en el rango [0, 0.95].")
        return d


class CodStressMatrixRow(BaseModel):
    return_rate: Decimal
    return_rate_pct: Decimal
    delivery_rate_pct: Decimal
    pre_ad_contribution_usd: Decimal
    expected_net_profit_usd: Decimal
    expected_net_margin_pct: Decimal
    max_cpa_usd: Decimal
    is_viable: bool


class CodSensitivityResponse(BaseModel):
    execution_mode: Literal["STATELESS_SIMULATION_ONLY"] = "STATELESS_SIMULATION_ONLY"
    currency: Literal["USD"] = "USD"
    units_per_order: int
    total_sale_price_usd: Decimal
    unit_supplier_cost_usd: Decimal
    total_supplier_cost_usd: Decimal
    shipping_cost_usd: Decimal
    return_shipping_cost_usd: Decimal
    cod_fee_usd: Decimal
    target_cpa_usd: Decimal
    return_rate: Decimal
    return_rate_pct: Decimal
    delivery_rate_pct: Decimal
    delivered_gross_margin_usd: Decimal
    pre_ad_contribution_usd: Decimal
    expected_net_profit_usd: Decimal
    expected_net_margin_pct: Decimal
    max_cpa_usd: Decimal
    max_return_rate_pct: Decimal
    is_viable: bool
    viability_status: Literal["VIABLE", "BREAK_EVEN", "UNVIABLE"]
    stress_matrix: list[CodStressMatrixRow]
    disclaimer: str = (
        "Simulación exploratoria determinista en memoria (Decimal). No se guarda en SQLite, "
        "no representa ganancias garantizadas y no modifica dropi_score_v1 ni el Hard Gatekeeper."
    )
