from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.research_links_service import ResearchLinksBundle

ExternalSourceType = Literal[
    "MERCADOLIBRE_EC_HITL",
    "META_ADS_LIBRARY_HITL",
    "TIKTOK_PUBLIC_HITL",
    "GOOGLE_SEARCH_TRENDS_HITL",
]
ObservationType = Literal[
    "AD_ACTIVITY",
    "PUBLISHED_PRICE",
    "COMPETITION_LISTINGS",
    "PUBLIC_TRANSACTION_SIGNAL",
    "SEARCH_INTEREST_OBSERVATION",
]
VerificationStatus = Literal[
    "VERIFIED_HITL",
    "UNVERIFIED",
    "REJECTED_MISMATCH",
    "INVALID_URL",
]
InputVerificationStatus = Literal[
    "VERIFIED_HITL",
    "UNVERIFIED",
    "REJECTED_MISMATCH",
]
EvidenceStatus = Literal[
    "OBSERVED",
    "EXPIRED",
    "UNVERIFIED",
    "INVALID_SOURCE",
    "SUPERSEDED",
]
PatchTargetEvidenceStatus = Literal["UNVERIFIED", "INVALID_SOURCE"]
ProductMatchConfidence = Literal[
    "MATCH_EXACT",
    "MATCH_CLOSE",
    "MATCH_UNCERTAIN",
    "MISMATCH",
]
ObservedCurrency = Literal["USD", "UNKNOWN"]
PricePresentationComparability = Literal[
    "COMPARABLE_EXACT",
    "COMPARABLE_WITH_DIFFERENCES",
    "NOT_COMPARABLE",
    "COMPARABILITY_UNKNOWN",
]
PublicSalesSignalTier = Literal[
    "NONE",
    "LOW_1_TO_10",
    "MEDIUM_11_TO_50",
    "HIGH_OVER_50",
]
TrendsRegion = Literal["EC", "EC-P", "EC-G", "EC-A", "EC-M", "EC-OTHER"]
TrendsTimeWindow = Literal["LAST_7_DAYS", "LAST_30_DAYS", "LAST_90_DAYS", "LAST_12_MONTHS"]
TrendsSearchType = Literal["WEB_SEARCH", "YOUTUBE_SEARCH", "GOOGLE_SHOPPING"]
TrendsTermMatchType = Literal["EXACT_PRODUCT_NAME", "GENERIC_CATEGORY_TERM", "BRAND_MODEL_TERM"]
TrendsNormalizationContext = Literal["SINGLE_TERM_STANDALONE", "MULTI_TERM_COMPARISON"]

ExternalDemandStatus = Literal[
    "NO_EVIDENCE",
    "AD_ACTIVITY_ONLY",
    "PUBLIC_SIGNAL_OBSERVED",
    "CONFLICTING",
    "EXPIRED_ONLY",
]
MarketCompetitionStatus = Literal[
    "UNKNOWN",
    "LOW_OBSERVED",
    "MODERATE_OBSERVED",
    "HIGH_OBSERVED",
    "CONFLICTING",
]
ExternalEvidenceQuality = Literal[
    "NONE",
    "LOW",
    "MEDIUM",
    "HIGH",
    "DEGRADED_CONFLICT",
]
DemandEvidenceQuality = Literal[
    "NONE",
    "NON_TRANSACTIONAL_ONLY",
    "SINGLE_SOURCE_VERIFIED",
    "MULTI_SOURCE_VERIFIED",
    "CONFLICTING",
]
MarketValidationStatus = Literal[
    "INSUFFICIENT_EVIDENCE",
    "EXTERNAL_EVIDENCE_OBSERVED",
    "PUBLIC_TRANSACTION_SIGNAL_OBSERVED",
    "CONFLICTING_EVIDENCE",
    "EXPIRED_EVIDENCE",
]
ActiveConflictReason = Literal[
    "PRICE_DISPERSION_EXCEEDS_1_50",
    "COMPETITION_EXTREME_BAND_CONFLICT",
    "PUBLIC_SALES_TIER_CONFLICT",
]

ALLOWED_HOSTS_BY_SOURCE: dict[str, frozenset[str]] = {
    "MERCADOLIBRE_EC_HITL": frozenset(
        {
            "mercadolibre.com.ec",
            "www.mercadolibre.com.ec",
            "articulo.mercadolibre.com.ec",
            "listado.mercadolibre.com.ec",
        }
    ),
    "META_ADS_LIBRARY_HITL": frozenset(
        {
            "facebook.com",
            "www.facebook.com",
            "web.facebook.com",
        }
    ),
    "TIKTOK_PUBLIC_HITL": frozenset(
        {
            "tiktok.com",
            "www.tiktok.com",
            "ads.tiktok.com",
        }
    ),
    "GOOGLE_SEARCH_TRENDS_HITL": frozenset(
        {
            "trends.google.com",
        }
    ),
}

ALLOWED_OBSERVATIONS_BY_SOURCE: dict[str, frozenset[str]] = {
    "MERCADOLIBRE_EC_HITL": frozenset(
        {"PUBLISHED_PRICE", "COMPETITION_LISTINGS", "PUBLIC_TRANSACTION_SIGNAL"}
    ),
    "META_ADS_LIBRARY_HITL": frozenset({"AD_ACTIVITY"}),
    "TIKTOK_PUBLIC_HITL": frozenset({"AD_ACTIVITY"}),
    "GOOGLE_SEARCH_TRENDS_HITL": frozenset({"SEARCH_INTEREST_OBSERVATION"}),
}

FORBIDDEN_URL_QUERY_KEYS = frozenset(
    {
        "access_token",
        "token",
        "auth",
        "apikey",
        "api_key",
        "password",
        "pwd",
        "secret",
        "email",
        "phone",
        "telefono",
        "celular",
    }
)

CANONICAL_DECIMAL_RE = re.compile(r"^[0-9]+(\.[0-9]{1,4})?$")
CANONICAL_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"


def format_canonical_utc(dt: datetime) -> str:
    """Serializa estrictamente en formato canónico único YYYY-MM-DDTHH:MM:SS.ffffff+00:00."""
    if dt.tzinfo is None:
        raise ValueError("El timestamp debe incluir zona horaria explícita.")
    return dt.astimezone(timezone.utc).strftime(CANONICAL_UTC_FORMAT)


def parse_and_normalize_canonical_utc(raw: str) -> str:
    """Parsea ISO-8601 con zona horaria explícita y devuelve formato UTC canónico único."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("El timestamp debe ser una cadena ISO-8601 con zona horaria.")
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError("Timestamp ISO-8601 inválido o fecha de calendario inexistente.") from exc
    if dt.tzinfo is None:
        raise ValueError("El timestamp debe incluir zona horaria explícita (UTC/offset).")
    return format_canonical_utc(dt)


def parse_canonical_utc_dt(raw: str) -> datetime:
    """Parsea timestamp canónico UTC ya normalizado."""
    return datetime.strptime(raw, CANONICAL_UTC_FORMAT).replace(tzinfo=timezone.utc)


def canonicalize_and_validate_url(url: str, source_type: str) -> tuple[str, str]:
    """Validación estrictamente offline de URL (cero HTTP, cero DNS, cero redirecciones)."""
    if not isinstance(url, str):
        raise ValueError("source_url debe ser texto.")
    cleaned = url.strip()
    if not (12 <= len(cleaned) <= 500):
        raise ValueError("source_url debe tener entre 12 y 500 caracteres.")
    if any(ch in cleaned for ch in ("\r", "\n", "\t", " ")):
        raise ValueError("source_url contiene espacios o saltos de línea prohibidos.")

    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "https":
        raise ValueError("source_url debe usar esquema https:// exclusivamente.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("source_url no puede contener credenciales embebidas (user:pass@).")

    hostname = (parts.hostname or "").lower()
    allowed_hosts = ALLOWED_HOSTS_BY_SOURCE.get(source_type, frozenset())
    if hostname not in allowed_hosts:
        raise ValueError(
            f"Hostname '{hostname}' no está autorizado para source_type='{source_type}'."
        )

    if source_type == "META_ADS_LIBRARY_HITL" and not parts.path.startswith("/ads/library"):
        raise ValueError("META_ADS_LIBRARY_HITL exige ruta '/ads/library'.")

    query_pairs = parse_qsl(parts.query, keep_blank_values=False)
    for key, _ in query_pairs:
        if key.lower() in FORBIDDEN_URL_QUERY_KEYS:
            raise ValueError(f"Parámetro sensible/PII prohibido en URL: '{key}'.")

    # Canonicalización determinista sin fragmento y con query ordenado
    norm_path = parts.path.rstrip("/") or "/"
    norm_query = urlencode(sorted(query_pairs))
    canonical_url = urlunsplit(("https", hostname, norm_path, norm_query, ""))
    url_sha256 = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
    return cleaned, url_sha256


class ExternalEvidenceCreateRequest(BaseModel):
    """Alta explícita HITL de evidencia externa (Zero-PII, sin notes, sin ttl_hours, extra='forbid')."""

    model_config = ConfigDict(extra="forbid")

    source_type: ExternalSourceType
    observation_type: ObservationType
    source_url: str = Field(..., min_length=12, max_length=500)
    observed_at_utc: str
    verification_status: InputVerificationStatus = "VERIFIED_HITL"
    product_match_confidence: ProductMatchConfidence = "MATCH_EXACT"

    # AD_ACTIVITY
    active_ads_count: int | None = Field(default=None, ge=0)
    oldest_ad_start_date_utc: str | None = None

    # PUBLISHED_PRICE
    observed_price_amount: Decimal | None = None
    observed_currency: ObservedCurrency | None = None
    price_presentation_comparability: PricePresentationComparability | None = None

    # COMPETITION_LISTINGS
    observed_listings_count: int | None = Field(default=None, ge=0)
    observed_sellers_count: int | None = Field(default=None, ge=0)

    # PUBLIC_TRANSACTION_SIGNAL (señal de ventas separada de reseñas)
    public_sales_signal_tier: PublicSalesSignalTier | None = None
    verified_reviews_count: int | None = Field(default=None, ge=0)

    # SEARCH_INTEREST_OBSERVATION (Google Trends con contexto obligatorio)
    search_interest_index: int | None = Field(default=None, ge=0, le=100)
    trends_region: TrendsRegion | None = None
    trends_time_window: TrendsTimeWindow | None = None
    trends_search_type: TrendsSearchType | None = None
    trends_term_match_type: TrendsTermMatchType | None = None
    trends_normalization_context: TrendsNormalizationContext | None = None

    @field_validator("observed_at_utc", mode="before")
    @classmethod
    def _validate_observed_at(cls, v: object) -> str:
        return parse_and_normalize_canonical_utc(v)  # type: ignore[arg-type]

    @field_validator("oldest_ad_start_date_utc", mode="before")
    @classmethod
    def _validate_oldest_ad_date(cls, v: object) -> str | None:
        if v is None:
            return None
        return parse_and_normalize_canonical_utc(v)  # type: ignore[arg-type]

    @field_validator("observed_price_amount", mode="before")
    @classmethod
    def _validate_price_decimal(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("observed_price_amount no puede ser booleano.")
        try:
            d = Decimal(str(v).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("observed_price_amount debe ser un número decimal válido.") from exc
        if not d.is_finite() or d <= Decimal("0"):
            raise ValueError("observed_price_amount debe ser finito y estrictamente mayor que 0.")
        normalized = format(d.normalize(), "f")
        if not CANONICAL_DECIMAL_RE.match(normalized) or len(normalized) > 18:
            raise ValueError("observed_price_amount excede la precisión decimal permitida (máx. 4 decimales).")
        return d

    @model_validator(mode="after")
    def _validate_cross_field_coherence(self) -> ExternalEvidenceCreateRequest:
        # 1. Validación offline de URL + allowlist de source_type
        canonicalize_and_validate_url(self.source_url, self.source_type)

        # 2. Correspondencia estricta source_type <-> observation_type
        allowed_obs = ALLOWED_OBSERVATIONS_BY_SOURCE[self.source_type]
        if self.observation_type not in allowed_obs:
            raise ValueError(
                f"observation_type='{self.observation_type}' no está permitido para source_type='{self.source_type}'."
            )

        # 3. Validar timestamp no futuro más allá de clock_skew_tolerance_seconds = 300
        now_utc = datetime.now(timezone.utc)
        obs_dt = parse_canonical_utc_dt(self.observed_at_utc)
        if obs_dt > (now_utc + timedelta(seconds=300)):
            raise ValueError("observed_at_utc excede la tolerancia de reloj futuro (300 s).")

        if self.oldest_ad_start_date_utc is not None:
            ad_dt = parse_canonical_utc_dt(self.oldest_ad_start_date_utc)
            if ad_dt > obs_dt:
                raise ValueError("oldest_ad_start_date_utc no puede ser posterior a observed_at_utc.")

        # 4. Paridad condicional 1-a-1 en las 5 ramas
        ad_fields = (self.active_ads_count, self.oldest_ad_start_date_utc)
        price_fields = (
            self.observed_price_amount,
            self.observed_currency,
            self.price_presentation_comparability,
        )
        comp_fields = (self.observed_listings_count, self.observed_sellers_count)
        tx_fields = (self.public_sales_signal_tier, self.verified_reviews_count)
        trends_fields = (
            self.search_interest_index,
            self.trends_region,
            self.trends_time_window,
            self.trends_search_type,
            self.trends_term_match_type,
            self.trends_normalization_context,
        )

        if self.observation_type == "AD_ACTIVITY":
            if self.active_ads_count is None:
                raise ValueError("AD_ACTIVITY requiere active_ads_count.")
            if any(x is not None for x in (*price_fields, *comp_fields, *tx_fields, *trends_fields)):
                raise ValueError("AD_ACTIVITY no admite campos de otros tipos de observación.")
        elif self.observation_type == "PUBLISHED_PRICE":
            if any(x is None for x in price_fields):
                raise ValueError(
                    "PUBLISHED_PRICE requiere observed_price_amount, observed_currency y price_presentation_comparability."
                )
            if any(x is not None for x in (*ad_fields, *comp_fields, *tx_fields, *trends_fields)):
                raise ValueError("PUBLISHED_PRICE no admite campos de otros tipos de observación.")
        elif self.observation_type == "COMPETITION_LISTINGS":
            if self.observed_listings_count is None:
                raise ValueError("COMPETITION_LISTINGS requiere observed_listings_count.")
            if any(x is not None for x in (*ad_fields, *price_fields, *tx_fields, *trends_fields)):
                raise ValueError("COMPETITION_LISTINGS no admite campos de otros tipos de observación.")
        elif self.observation_type == "PUBLIC_TRANSACTION_SIGNAL":
            if self.public_sales_signal_tier is None and self.verified_reviews_count is None:
                raise ValueError(
                    "PUBLIC_TRANSACTION_SIGNAL requiere al menos public_sales_signal_tier o verified_reviews_count."
                )
            if any(x is not None for x in (*ad_fields, *price_fields, *comp_fields, *trends_fields)):
                raise ValueError("PUBLIC_TRANSACTION_SIGNAL no admite campos de otros tipos de observación.")
        elif self.observation_type == "SEARCH_INTEREST_OBSERVATION":
            if any(x is None for x in trends_fields):
                raise ValueError(
                    "SEARCH_INTEREST_OBSERVATION requiere search_interest_index y los 5 campos de contexto trends_*."
                )
            if any(x is not None for x in (*ad_fields, *price_fields, *comp_fields, *tx_fields)):
                raise ValueError("SEARCH_INTEREST_OBSERVATION no admite campos de otros tipos de observación.")

        return self


class ExternalEvidenceStatusPatchRequest(BaseModel):
    """Transición explícita humana permitida: OBSERVED -> UNVERIFIED/INVALID_SOURCE o UNVERIFIED -> INVALID_SOURCE."""

    model_config = ConfigDict(extra="forbid")

    evidence_status: PatchTargetEvidenceStatus


class ExternalEvidenceRecord(BaseModel):
    evidence_id: int
    product_id: int
    source_type: ExternalSourceType
    observation_type: ObservationType
    source_url: str
    canonical_url_sha256: str
    observed_at_utc: str
    expires_at_utc: str
    verification_status: VerificationStatus
    stored_evidence_status: EvidenceStatus
    effective_evidence_status: EvidenceStatus
    product_match_confidence: ProductMatchConfidence
    active_ads_count: int | None = None
    oldest_ad_start_date_utc: str | None = None
    observed_price_amount: Decimal | None = None
    observed_currency: ObservedCurrency | None = None
    price_presentation_comparability: PricePresentationComparability | None = None
    observed_listings_count: int | None = None
    observed_sellers_count: int | None = None
    public_sales_signal_tier: PublicSalesSignalTier | None = None
    verified_reviews_count: int | None = None
    search_interest_index: int | None = None
    trends_region: TrendsRegion | None = None
    trends_time_window: TrendsTimeWindow | None = None
    trends_search_type: TrendsSearchType | None = None
    trends_term_match_type: TrendsTermMatchType | None = None
    trends_normalization_context: TrendsNormalizationContext | None = None
    superseded_by_evidence_id: int | None = None
    created_at_utc: str
    is_idempotent_repeat: bool = False


class VerifiedReviewsSummary(BaseModel):
    has_verified_reviews: bool
    max_verified_reviews_count: int | None = None
    reviews_evidence_ids: list[int] = Field(default_factory=list)


class TrendsContextGroup(BaseModel):
    trends_region: TrendsRegion
    trends_time_window: TrendsTimeWindow
    trends_search_type: TrendsSearchType
    trends_term_match_type: TrendsTermMatchType
    trends_normalization_context: TrendsNormalizationContext
    latest_index: int
    evidence_ids: list[int] = Field(default_factory=list)


class EvidenceTraceability(BaseModel):
    active_evidence_ids: list[int] = Field(default_factory=list)
    demand_evidence_ids: list[int] = Field(default_factory=list)
    competition_evidence_ids: list[int] = Field(default_factory=list)
    price_evidence_ids: list[int] = Field(default_factory=list)
    reviews_evidence_ids: list[int] = Field(default_factory=list)
    trends_evidence_ids: list[int] = Field(default_factory=list)
    conflicting_evidence_ids: list[int] = Field(default_factory=list)


class ExternalMarketAssessment(BaseModel):
    market_validation_status: MarketValidationStatus
    external_demand_status: ExternalDemandStatus
    market_competition_status: MarketCompetitionStatus
    external_evidence_quality: ExternalEvidenceQuality
    demand_evidence_quality: DemandEvidenceQuality
    price_conflict: bool
    competition_conflict: bool
    transaction_signal_conflict: bool
    active_conflict_reasons: list[ActiveConflictReason] = Field(default_factory=list)
    verified_reviews_summary: VerifiedReviewsSummary
    trends_context_groups: list[TrendsContextGroup] = Field(default_factory=list)
    active_evidence_count: int
    expired_evidence_count: int
    distinct_active_sources: int
    evidence_traceability: EvidenceTraceability
    disclaimer: str = (
        "Los estados externos describen únicamente la evidencia HITL vigente registrada; "
        "no garantizan demanda comercial general ni ventas futuras y no modifican dropi_score_v1."
    )


class ProductExternalEvidenceResponse(BaseModel):
    product_id: int
    product_name: str
    assessment: ExternalMarketAssessment
    history: list[ExternalEvidenceRecord]


class WatchlistMarketValidationItem(BaseModel):
    product_id: int
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    priority: Literal["HIGH", "MEDIUM", "LOW"]
    watch_reason: str
    # Referencia financiera congelada (solo lectura desde scoring.py)
    gatekeeper_passed: bool
    dropi_score_v1: Decimal
    projected_sale_price_usd: Decimal
    supplier_price_usd: Decimal
    pre_ad_contribution_usd: Decimal | None = None
    # Bloque externo independiente (Fase 2B v1.3)
    external_market_assessment: ExternalMarketAssessment
    research_links: ResearchLinksBundle | None = None


class WatchlistMarketValidationResponse(BaseModel):
    total_watchlist_products: int
    ttl_policy_hours: dict[str, int]
    price_conflict_ratio_threshold: Decimal
    interpretation_notice: str = (
        "INSUFFICIENT_EVIDENCE indica únicamente que todavía no hay evidencia externa suficiente registrada; "
        "no demuestra ausencia de demanda ni falta de potencial comercial. dropi_score_v1 permanece congelado."
    )
    items: list[WatchlistMarketValidationItem]


class CsrfTokenResponse(BaseModel):
    csrf_token: str
    header_name: Literal["X-Dropi-CSRF"] = "X-Dropi-CSRF"
