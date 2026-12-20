from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_CONTROL_WHITESPACE_RE = re.compile(r"[\r\n\t]+")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")

# Campos PII prohibidos por política de arquitectura Zero-PII
FORBIDDEN_PII_KEYS = frozenset(
    {
        "phone",
        "customer_phone",
        "client_email",
        "customer_email",
        "dni",
        "customer_name",
        "customer_surname",
        "customer_address",
        "buyer_phone",
    }
)


def sanitize_text(value: str | None) -> str | None:
    """Elimina retornos de carro (\r\n), tabulaciones y espacios redundantes."""
    if value is None:
        return None
    cleaned = _CONTROL_WHITESPACE_RE.sub(" ", value)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


class VariantAttributeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1)
    value: str = Field(..., min_length=1)

    @field_validator("name", "value", mode="before")
    @classmethod
    def _clean(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("El atributo debe ser texto")
        cleaned = sanitize_text(v)
        if not cleaned:
            raise ValueError("El atributo no puede estar vacío")
        return cleaned


class ProductVariantIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = Field(..., ge=1)
    sku: str | None = None
    stock: int = Field(..., ge=0)
    sale_price: Decimal = Field(..., ge=Decimal("0"))
    suggested_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    attributes: list[VariantAttributeIn] = Field(default_factory=list)

    @field_validator("sku", mode="before")
    @classmethod
    def _clean_sku(cls, v: object) -> str | None:
        if v is None:
            return None
        return sanitize_text(str(v))


class DropiProductIn(BaseModel):
    """Esquema estricto Pydantic v2 para productos provenientes de `list_products` del MCP."""

    model_config = ConfigDict(extra="ignore")

    id: int = Field(..., ge=1)
    sku: str | None = None
    name: str = Field(..., min_length=1)
    sale_price: Decimal = Field(..., ge=Decimal("0"))
    suggested_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    stock: int = Field(..., ge=0)
    supplier_id: int | None = Field(default=None, ge=1)
    categories: list[str] = Field(default_factory=list)
    variations: list[ProductVariantIn] = Field(default_factory=list)

    # Campos derivados y explícitamente marcados como UNKNOWN según cierre Fase 0
    product_type: Literal["SIMPLE", "VARIABLE"] = "SIMPLE"
    supplier_name: Literal["UNKNOWN"] = "UNKNOWN"
    warehouse_id: Literal["UNKNOWN"] = "UNKNOWN"
    origin_city: Literal["UNKNOWN"] = "UNKNOWN"

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("El nombre del producto debe ser texto")
        cleaned = sanitize_text(v)
        if not cleaned:
            raise ValueError("El nombre del producto no puede estar vacío")
        return cleaned

    @field_validator("sku", mode="before")
    @classmethod
    def _clean_sku(cls, v: object) -> str | None:
        if v is None:
            return None
        return sanitize_text(str(v))

    @field_validator("categories", mode="before")
    @classmethod
    def _clean_categories(cls, v: object) -> list[str]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("categories debe ser una lista")
        result: list[str] = []
        for item in v:
            cleaned = sanitize_text(str(item))
            if cleaned:
                result.append(cleaned)
        return result

    @model_validator(mode="after")
    def _derive_product_type(self) -> DropiProductIn:
        # Derivación determinista: variaciones presentes => VARIABLE, vacías => SIMPLE
        self.product_type = "VARIABLE" if len(self.variations) > 0 else "SIMPLE"
        # Siempre forzar UNKNOWN para proveedor/bodega/ciudad desde MCP
        self.supplier_name = "UNKNOWN"
        self.warehouse_id = "UNKNOWN"
        self.origin_city = "UNKNOWN"
        return self


class ShippingQuoteCarrierIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    carrier: str = Field(..., min_length=1)
    service: str = Field(default="normal")
    shipping_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    error: str | None = None

    @field_validator("carrier", "service", mode="before")
    @classmethod
    def _clean_str(cls, v: object) -> str:
        cleaned = sanitize_text(str(v))
        if not cleaned:
            raise ValueError("Campo de transportadora vacío")
        return cleaned


class ShippingQuoteIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    product_id: int = Field(..., ge=1)
    city_id: int = Field(..., ge=1)
    city_name: str = Field(..., min_length=1)
    cash_on_delivery: bool = True
    currency: Literal["USD"] = "USD"
    carriers: list[ShippingQuoteCarrierIn] = Field(default_factory=list)
    # Puentes opcionales retrocompatibles Fase 2A (omitidos del SHA-256 si son None)
    variant_id: int | None = Field(default=None, ge=1)
    captured_at_utc: str | None = None

    @field_validator("city_name", mode="before")
    @classmethod
    def _clean_city(cls, v: object) -> str:
        cleaned = sanitize_text(str(v))
        if not cleaned:
            raise ValueError("city_name no puede estar vacío")
        return cleaned

    @field_validator("captured_at_utc", mode="before")
    @classmethod
    def _normalize_utc_timestamp(cls, v: object) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str) or not v.strip():
            raise ValueError("captured_at_utc debe ser un timestamp ISO-8601 con zona horaria")
        raw = v.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("captured_at_utc no es un timestamp ISO-8601 válido") from exc
        if dt.tzinfo is None:
            raise ValueError("captured_at_utc debe incluir zona horaria explícita (UTC/offset)")
        return dt.astimezone(timezone.utc).isoformat()


class CategoryCaptureResultIn(BaseModel):
    """Metadatos declarados por categoría con validación anti-contradicciones (Fase 2A v4.2)."""

    model_config = ConfigDict(extra="forbid")

    category_id: int = Field(..., ge=1)
    category_name: str = Field(..., min_length=1)
    pages_requested: int = Field(..., ge=0)
    pages_succeeded: int = Field(..., ge=0)
    pages_failed: int = Field(default=0, ge=0)
    items_received: int = Field(default=0, ge=0)
    errors_count: int = Field(default=0, ge=0)
    retries_count: int = Field(default=0, ge=0)
    stop_reason: Literal["EMPTY_PAGE", "MAX_PAGES_CAP", "FAILED", "UNKNOWN"]
    scope_completeness: Literal["COMPLETE_EMPTY_PAGE", "PARTIAL_CAP", "INCOMPLETE_ERROR", "UNKNOWN"]

    @field_validator("category_name", mode="before")
    @classmethod
    def _clean_cat_name(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("category_name debe ser texto")
        cleaned = sanitize_text(v)
        if not cleaned:
            raise ValueError("category_name no puede estar vacío")
        return cleaned

    @model_validator(mode="after")
    def _validate_consistency(self) -> CategoryCaptureResultIn:
        if self.pages_succeeded + self.pages_failed != self.pages_requested:
            raise ValueError(
                "Contradicción aritmética: pages_succeeded + pages_failed debe ser igual a pages_requested"
            )
        if self.stop_reason == "EMPTY_PAGE" and (self.pages_failed > 0 or self.errors_count > 0):
            raise ValueError(
                "Contradicción lógica: stop_reason='EMPTY_PAGE' es incompatible con pages_failed > 0 o errors_count > 0"
            )
        if self.scope_completeness == "COMPLETE_EMPTY_PAGE" and (
            self.stop_reason != "EMPTY_PAGE" or self.pages_failed > 0 or self.errors_count > 0
        ):
            raise ValueError(
                "Contradicción lógica: scope_completeness='COMPLETE_EMPTY_PAGE' exige stop_reason='EMPTY_PAGE', pages_failed=0 y errors_count=0"
            )
        if self.scope_completeness == "PARTIAL_CAP" and (
            self.stop_reason != "MAX_PAGES_CAP" or self.pages_failed > 0
        ):
            raise ValueError(
                "Contradicción lógica: scope_completeness='PARTIAL_CAP' exige stop_reason='MAX_PAGES_CAP' y pages_failed=0"
            )
        if self.scope_completeness == "INCOMPLETE_ERROR" and (
            self.pages_failed == 0 and self.errors_count == 0 and self.stop_reason != "FAILED"
        ):
            raise ValueError(
                "Contradicción lógica: scope_completeness='INCOMPLETE_ERROR' exige pages_failed > 0, errors_count > 0 o stop_reason='FAILED'"
            )
        if self.pages_failed > 0 and self.scope_completeness != "INCOMPLETE_ERROR":
            raise ValueError(
                "Contradicción lógica: con pages_failed > 0, scope_completeness debe ser 'INCOMPLETE_ERROR'"
            )
        return self


class CaptureMetadataIn(BaseModel):
    """Metadatos declarados de captura por corrida (opcional y retrocompatible)."""

    model_config = ConfigDict(extra="forbid")

    procedure_version: str = Field(..., min_length=1)
    order_by: str | None = None
    order_type: Literal["asc", "desc"] | None = None
    page_size: int | None = Field(default=None, ge=1, le=100)
    normalized_filters: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    retries_affecting_integrity: int = Field(default=0, ge=0)
    categories: list[CategoryCaptureResultIn] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_unique_categories(self) -> CaptureMetadataIn:
        cat_ids = [c.category_id for c in self.categories]
        if len(cat_ids) != len(set(cat_ids)):
            raise ValueError("category_id duplicado en capture_metadata.categories")
        return self


class OrderStatusIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    company: str | None = None

    @field_validator("id", "name", mode="before")
    @classmethod
    def _clean_required(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("El estado debe ser texto")
        cleaned = sanitize_text(v)
        if not cleaned:
            raise ValueError("El estado no puede quedar vacío tras sanitizar")
        return cleaned

    @field_validator("company", mode="before")
    @classmethod
    def _clean_company(cls, v: object) -> str | None:
        if v is None:
            return None
        return sanitize_text(str(v))


class SnapshotIngestRequest(BaseModel):
    """Payload de ingesta validada proveniente del MCP oficial de Dropi Ecuador."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["dropi_mcp"] = "dropi_mcp"
    schema_version: str = Field(default="1.0.0", min_length=1)
    currency: Literal["USD"] = "USD"
    products: list[DropiProductIn] = Field(default_factory=list)
    shipping_quotes: list[ShippingQuoteIn] = Field(default_factory=list)
    statuses: list[OrderStatusIn] = Field(default_factory=list)
    # Puente opcional retrocompatible Fase 2A (omitido del SHA-256 si es None)
    capture_metadata: CaptureMetadataIn | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_pii_keys(cls, data: object) -> object:
        def _scan(obj: object) -> None:
            if isinstance(obj, dict):
                for key, val in obj.items():
                    if str(key).lower() in FORBIDDEN_PII_KEYS:
                        raise ValueError(
                            f"Campo PII prohibido por arquitectura Zero-PII: '{key}'"
                        )
                    _scan(val)
            elif isinstance(obj, list):
                for item in obj:
                    _scan(item)

        _scan(data)
        return data


class SnapshotIngestResponse(BaseModel):
    run_id: str
    status: Literal["COMPLETED"]
    payload_sha256: str
    products_ingested: int
    variants_ingested: int
    quotes_ingested: int
    statuses_ingested: int
    inventory_decrease_signals: int
