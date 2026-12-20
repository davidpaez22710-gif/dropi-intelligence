from __future__ import annotations

from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, Field


class VariantStockAlert(BaseModel):
    variant_id: int
    sku: str | None = None
    attributes: list[dict[str, str]] = Field(default_factory=list)
    stock_qty: int
    is_oos: bool
    delta_stock: int | None = None
    inventory_signal: str


class CodFinancialBreakdown(BaseModel):
    currency: Literal["USD"] = "USD"
    projected_sale_price_usd: Decimal
    supplier_price_usd: Decimal
    worst_case_shipping_usd: Decimal | None = None
    shipping_source: Literal["OBSERVED_QUITO_GYE", "OBSERVED_SINGLE_CITY", "UNKNOWN"]
    return_rate: Decimal
    return_shipping_usd: Decimal | None = None
    cod_fees_usd: Decimal
    estimated_cpa_usd: Decimal
    pre_ad_contribution_usd: Decimal | None = None
    expected_net_profit_usd: Decimal | None = None
    expected_net_margin_ratio: Decimal | None = None
    max_tolerable_cpa_usd: Decimal | None = None


class GatekeeperResult(BaseModel):
    passed: bool
    rejection_reasons: list[str] = Field(default_factory=list)


class OpportunityItem(BaseModel):
    product_id: int
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    supplier_id: int | None
    supplier_name: Literal["UNKNOWN"] = "UNKNOWN"
    warehouse_id: Literal["UNKNOWN"] = "UNKNOWN"
    origin_city: Literal["UNKNOWN"] = "UNKNOWN"
    availability_status: Literal["IN_STOCK", "PARTIAL_VARIANT_OOS", "FULL_PRODUCT_OOS"]
    computed_total_stock: int
    active_variants_count: int | None = None
    total_variants_count: int | None = None
    oos_variants_alerts: list[VariantStockAlert] = Field(default_factory=list)
    inventory_signals: list[str] = Field(default_factory=list)
    financials: CodFinancialBreakdown
    gatekeeper: GatekeeperResult
    dropi_score_v1: Decimal = Field(..., description="Hipótesis inicial v1.0 (0-100); 0 si falla Gatekeeper")
    same_warehouse_bundles_enabled: bool = False


class RadarOpportunitiesResponse(BaseModel):
    total_evaluated: int
    total_passed_gatekeeper: int
    include_rejected: bool
    opportunities: list[OpportunityItem]
