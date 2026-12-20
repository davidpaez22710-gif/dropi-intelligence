from __future__ import annotations

from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.radar import (
    CodFinancialBreakdown,
    GatekeeperResult,
    VariantStockAlert,
)


class DashboardSummaryResponse(BaseModel):
    total_products: int
    simple_products: int
    variable_products: int
    eligible_products: int
    rejected_products: int
    low_stock_products: int
    partial_variant_oos_products: int
    full_product_oos_products: int
    oos_variants_total: int
    latest_ingest_at_utc: str | None
    latest_run_id: str | None
    latest_run_status: str | None
    total_runs: int
    sqlite_journal_mode: str
    sqlite_integrity_ok: bool
    is_full_catalog: Literal[False] = False
    catalog_scope_notice: str = (
        "Los datos mostrados corresponden exclusivamente al último lote ingerido y no representan "
        "el catálogo completo de Dropi Ecuador."
    )


class ProductVariantDetail(BaseModel):
    variant_id: int
    sku: str | None = None
    attributes: list[dict[str, str]] = Field(default_factory=list)
    stock_qty: int
    sale_price_usd: Decimal
    suggested_price_usd: Decimal | None = None
    is_oos: bool
    delta_stock: int | None = None
    inventory_signal: str
    captured_at_utc: str


class StockSnapshotHistoryItem(BaseModel):
    snapshot_id: int
    run_id: str
    variant_id: int | None = None
    sale_price_usd: Decimal
    suggested_price_usd: Decimal | None = None
    stock_qty: int
    delta_stock: int | None = None
    inventory_signal: str
    captured_at_utc: str


class ShippingQuoteRecord(BaseModel):
    run_id: str
    city_id: int
    city_name: str
    carrier: str
    service: str
    shipping_cost_usd: Decimal
    cash_on_delivery: bool
    captured_at_utc: str


class ProductDetailResponse(BaseModel):
    product_id: int
    sku: str | None = None
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    supplier_id: int | None = None
    supplier_name: Literal["UNKNOWN"] = "UNKNOWN"
    warehouse_id: Literal["UNKNOWN"] = "UNKNOWN"
    origin_city: Literal["UNKNOWN"] = "UNKNOWN"
    currency: Literal["USD"] = "USD"
    categories: list[str] = Field(default_factory=list)
    first_seen_at: str
    last_seen_at: str
    availability_status: Literal["IN_STOCK", "PARTIAL_VARIANT_OOS", "FULL_PRODUCT_OOS"]
    computed_total_stock: int
    active_variants_count: int | None = None
    total_variants_count: int | None = None
    variants: list[ProductVariantDetail] = Field(default_factory=list)
    oos_variants_alerts: list[VariantStockAlert] = Field(default_factory=list)
    inventory_signals: list[str] = Field(default_factory=list)
    snapshot_history: list[StockSnapshotHistoryItem] = Field(default_factory=list)
    shipping_quotes: list[ShippingQuoteRecord] = Field(default_factory=list)
    financials: CodFinancialBreakdown
    gatekeeper: GatekeeperResult
    dropi_score_v1: Decimal
    same_warehouse_bundles_enabled: bool = False


class ProductSimulateRequest(BaseModel):
    """Entrada stateless para simulación What-If en el backend (Decimal exacto, cero escrituras)."""

    model_config = ConfigDict(extra="forbid")

    projected_sale_price_usd: Decimal | None = Field(default=None, gt=Decimal("0"))
    estimated_cpa_usd: Decimal | None = Field(default=None, ge=Decimal("0"))
    return_rate: Decimal | None = Field(default=None, ge=Decimal("0"), lt=Decimal("1"))
    cod_fees_usd: Decimal | None = Field(default=None, ge=Decimal("0"))


class ProductSimulateResponse(BaseModel):
    product_id: int
    name: str
    is_simulation: Literal[True] = True
    disclaimer: str = (
        "Simulación financiera stateless calculada por el motor determinista (Decimal). "
        "No representa ganancias reales comprobadas ni modifica la base de datos."
    )
    financials: CodFinancialBreakdown
    gatekeeper: GatekeeperResult
    dropi_score_v1: Decimal


class SnapshotRunSummary(BaseModel):
    run_id: str
    started_at_utc: str
    finished_at_utc: str | None = None
    source: str
    schema_version: str
    status: str
    items_ingested: int
    payload_sha256: str
    products_count: int
    variants_count: int
    quotes_count: int
    is_idempotent_repeat: bool


class SnapshotRunsResponse(BaseModel):
    total_runs: int
    runs: list[SnapshotRunSummary]


class SnapshotRunDetailItem(BaseModel):
    product_id: int
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    variant_id: int | None = None
    sale_price_usd: Decimal
    suggested_price_usd: Decimal | None = None
    stock_qty: int
    delta_stock: int | None = None
    inventory_signal: str
    captured_at_utc: str


class SnapshotRunDetailResponse(BaseModel):
    run: SnapshotRunSummary
    snapshots: list[SnapshotRunDetailItem]
    shipping_quotes: list[ShippingQuoteRecord]


class AuditLogEntry(BaseModel):
    audit_id: int
    timestamp_utc: str
    actor: str
    tool_name: str
    decision: Literal["ALLOWED", "DENIED"]
    reason: str


class AuditLogResponse(BaseModel):
    total_entries: int
    denied_count: int
    entries: list[AuditLogEntry]
