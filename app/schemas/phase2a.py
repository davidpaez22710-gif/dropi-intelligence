from __future__ import annotations

from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from app.services.comparison_service import ComparisonEntry
from app.services.research_links_service import ResearchLinksBundle

WatchlistPriority = Literal["HIGH", "MEDIUM", "LOW"]
WatchlistReason = Literal[
    "MANUAL_REVIEW",
    "GATEKEEPER_APPROVED",
    "HIGH_GROSS_MARGIN_UNKNOWN_SHIPPING",
    "MONITOR_STOCK",
]
DestinationQuoteStatus = Literal[
    "OBSERVED",
    "UNKNOWN",
    "EXPIRED",
    "FUTURE_TIMESTAMP",
    "UNVERIFIABLE_TIMESTAMP",
    "VARIANT_UNATTRIBUTED",
    "PINNED_VARIANT_UNOBSERVED",
]
WatchlistAvailabilityStatus = Literal[
    "IN_STOCK",
    "PARTIAL_VARIANT_OOS",
    "FULL_PRODUCT_OOS",
    "TARGET_VARIANT_OOS",
    "PINNED_VARIANT_UNOBSERVED",
    "NO_ACTIVE_VARIANT_FOR_VARIABLE",
    "UNKNOWN_STOCK",
]
QuoteBlockReason = Literal[
    "LOW_STOCK_BELOW_20",
    "FULL_PRODUCT_OOS",
    "NO_ACTIVE_VARIANT_FOR_VARIABLE",
    "TARGET_VARIANT_OOS",
    "PINNED_VARIANT_UNOBSERVED",
    "UNKNOWN_STOCK",
]
VariantSelectionMode = Literal[
    "NOT_APPLICABLE_SIMPLE",
    "USER_PINNED",
    "AUTO_HIGHEST_STOCK",
    "NO_ACTIVE_VARIANT",
]


class WatchlistUpsertRequest(BaseModel):
    """Zero-PII por diseño: SIN campo notes y extra='forbid'."""

    model_config = ConfigDict(extra="forbid")

    priority: WatchlistPriority = "MEDIUM"
    watch_reason: WatchlistReason = "MANUAL_REVIEW"
    target_variant_id: int | None = Field(default=None, ge=1)


class WatchlistItemResponse(BaseModel):
    product_id: int
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    priority: WatchlistPriority
    watch_reason: WatchlistReason
    target_variant_id: int | None = None
    observed_product_stock_qty: int | None = None
    observed_target_variant_stock_qty: int | None = None
    evaluated_variant_id: int | None = None
    variant_selection_mode: VariantSelectionMode
    availability_status: WatchlistAvailabilityStatus
    observed_at_utc: str | None = None
    source_run_id: str | None = None
    quito_802: DestinationQuoteStatus
    guayaquil_732: DestinationQuoteStatus
    needs_shipping_quote: bool
    quote_planning_blocked: bool
    quote_planning_block_reason: QuoteBlockReason | None = None
    gatekeeper_passed: bool
    dropi_score_v1: Decimal
    projected_sale_price_usd: Decimal
    supplier_price_usd: Decimal
    pre_ad_contribution_usd: Decimal | None = None
    research_links: ResearchLinksBundle | None = None
    created_at_utc: str
    updated_at_utc: str


class WatchlistListResponse(BaseModel):
    total_items: int
    items_with_pending_quotes: int
    items_blocked_for_quoting: int
    quote_ttl_hours: int
    clock_skew_tolerance_seconds: int
    freshness_notice: str = (
        "El stock y la disponibilidad reflejan exclusivamente el último snapshot histórico indicado "
        "por source_run_id y observed_at_utc; no constituyen disponibilidad en tiempo real."
    )
    items: list[WatchlistItemResponse]


class WatchlistDeleteResponse(BaseModel):
    product_id: int
    deleted: bool
    status: Literal["DELETED", "ALREADY_ABSENT"]


class PendingQuotePlanItem(BaseModel):
    pending_quote_id: str
    suggested_batch_number: int
    product_id: int
    product_name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    variant_id: int | None = None
    destination_city_id: Literal[802, 732]
    destination_city_name: Literal["QUITO", "GUAYAQUIL"]
    reference_run_id: str
    inclusion_reason: Literal[
        "MISSING_QUITO_802",
        "MISSING_GUAYAQUIL_732",
        "MISSING_BOTH_DESTINATIONS",
        "EXPIRED_QUOTE",
        "MISSING_VARIANT_ATTRIBUTED_QUOTE",
        "UNVERIFIABLE_OR_FUTURE_QUOTE",
    ]


class ExcludedQuoteCandidate(BaseModel):
    product_id: int
    exclusion_reason: Literal[
        "ALREADY_QUOTED_BOTH_DESTINATIONS",
        "LOW_STOCK_BELOW_20",
        "FULL_PRODUCT_OOS",
        "NO_ACTIVE_VARIANT_FOR_VARIABLE",
        "TARGET_VARIANT_OOS",
        "PINNED_VARIANT_UNOBSERVED",
        "UNKNOWN_STOCK",
    ]


class QuotePlanResponse(BaseModel):
    execution_mode: Literal["DECLARATIVE_PLAN_ONLY"] = "DECLARATIVE_PLAN_ONLY"
    max_calls_per_batch: int
    quote_ttl_hours: int
    total_pending_calls: int
    total_batches: int
    disclaimer: str = (
        "Plan declarativo generado localmente. Este servidor no invoca MCP, no realiza cotizaciones reales "
        "ni ejecuta procesos externos; la ejecución es asistida vía Antigravity bajo MCPAllowlistGuard."
    )
    items: list[PendingQuotePlanItem]
    excluded_watchlist_products: list[ExcludedQuoteCandidate]


class CategoryComparabilityItem(BaseModel):
    category_id: int
    category_name: str
    status: Literal["COMPARABLE", "COMPARABLE_WITH_WARNINGS", "INCOMPATIBLE_OR_UNKNOWN"]
    reasons: list[str] = Field(default_factory=list)


class ComparabilityWarning(BaseModel):
    code: str
    detail: str


class ServerMetadataVerification(BaseModel):
    baseline_declared_items_sum: int | None = None
    baseline_actual_ingested: int
    target_declared_items_sum: int | None = None
    target_actual_ingested: int
    arithmetic_consistent: bool | None = None
    note: str = (
        "El servidor verifica únicamente coherencia aritmética y consistencia interna de los metadatos "
        "declarados; jamás certifica externamente la integridad de las respuestas de Dropi."
    )


class RunCaptureMetadataView(BaseModel):
    procedure_version: str = "UNKNOWN"
    order_by: str = "UNKNOWN"
    order_type: str = "UNKNOWN"
    page_size: int | Literal["UNKNOWN"] = "UNKNOWN"
    schema_version: str = "UNKNOWN"
    normalized_filters: dict | Literal["UNKNOWN"] = "UNKNOWN"
    retries_affecting_integrity: int | Literal["UNKNOWN"] = "UNKNOWN"
    categories_count: int = 0


class RunComparabilityReport(BaseModel):
    status: Literal["COMPARABLE", "COMPARABLE_WITH_WARNINGS", "INCOMPATIBLE_OR_UNKNOWN"]
    metadata_origin: Literal["DECLARED"] = "DECLARED"
    external_completeness_certified: Literal[False] = False
    baseline_metadata: RunCaptureMetadataView
    target_metadata: RunCaptureMetadataView
    server_verification: ServerMetadataVerification
    category_comparability: list[CategoryComparabilityItem] = Field(default_factory=list)
    warnings: list[ComparabilityWarning] = Field(default_factory=list)


class RunCompareResponse(BaseModel):
    baseline_run_id: str
    target_run_id: str
    t0_utc: str
    t1_utc: str
    elapsed_seconds: float
    interpretation_allowed: bool
    comparability: RunComparabilityReport
    total_products_t0: int
    total_products_t1: int
    counts_by_change_type: dict[str, int]
    counts_by_product_availability_state: dict[str, int]
    counting_units_notice: str = (
        "counts_by_change_type cuenta entidades de inventario comparables (productos SIMPLE + variantes VARIABLE); "
        "counts_by_product_availability_state cuenta productos distintos. No deben sumarse entre sí."
    )
    stock_increases: list[ComparisonEntry] = Field(default_factory=list)
    stock_decreases: list[ComparisonEntry] = Field(default_factory=list)
    new_products: list[ComparisonEntry] = Field(default_factory=list)
    products_not_returned: list[ComparisonEntry] = Field(default_factory=list)
    variants_new: list[ComparisonEntry] = Field(default_factory=list)
    variants_disappeared: list[ComparisonEntry] = Field(default_factory=list)
    partial_variant_oos: list[ComparisonEntry] = Field(default_factory=list)
    full_product_oos: list[ComparisonEntry] = Field(default_factory=list)
    unknown_stock: list[ComparisonEntry] = Field(default_factory=list)
    scope_framing_notice: str
    not_returned_clarification: str
    interpretation_disclaimer: str
