from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuración local del MVP Opción A de DROPI INTELLIGENCE."""

    model_config = SettingsConfigDict(
        env_prefix="DROPI_INTEL_",
        env_file=".env",
        extra="ignore",
    )

    app_name: str = "DROPI INTELLIGENCE"
    app_version: str = "0.1.0"
    host: str = Field(default="127.0.0.1", description="Bind estricto a localhost")
    port: int = Field(default=8000, ge=1, le=65535)

    # SQLite WAL local
    db_path: Path = Path("data/dropi.db")

    # Reglas de negocio y parámetros financieros COD por defecto (USD)
    default_return_rate: Decimal = Decimal("0.20")
    default_return_shipping_multiplier: Decimal = Decimal("1.00")
    default_cod_fees_usd: Decimal = Decimal("0.50")
    default_estimated_cpa_usd: Decimal = Decimal("6.00")
    min_pre_ad_contribution_usd: Decimal = Decimal("6.00")
    min_net_margin_ratio: Decimal = Decimal("0.12")
    min_stock_threshold: int = 20

    # Funcionalidades explícitamente deshabilitadas en MVP Fase 1
    enable_same_warehouse_bundles: bool = False
    enable_customer_fingerprint: bool = False

    # Vigencia temporal de cotizaciones COD (Fase 2A v4.2)
    quote_ttl_hours: int = 168
    clock_skew_tolerance_seconds: int = 300

    # Vigencia temporal congelada por fuente HITL y umbral de conflicto de precio (Fase 2B v1.3)
    external_evidence_ttl_hours_mercadolibre_ec: int = 168
    external_evidence_ttl_hours_meta_ads_library: int = 168
    external_evidence_ttl_hours_tiktok_public: int = 168
    external_evidence_ttl_hours_google_search_trends: int = 336
    price_conflict_ratio_threshold: Decimal = Decimal("1.50")


settings = Settings()
