from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from pydantic import AnyHttpUrl, Field, SecretStr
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

    # Integración Mercado Libre OAuth2 / API (opcional hasta aprobación y configuración local)
    ml_client_id: str | None = Field(default=None, min_length=5)
    ml_client_secret: SecretStr | None = Field(default=None, min_length=8)
    ml_redirect_uri: AnyHttpUrl = "https://github.com/davidpaez22710-gif/dropi-intelligence"
    ml_site_id: str = Field(default="MEC", pattern=r"^[A-Z]{3}$")
    ml_auth_base_url: AnyHttpUrl = "https://auth.mercadolibre.com.ec"
    ml_api_base_url: AnyHttpUrl = "https://api.mercadolibre.com"
    ml_api_timeout_seconds: float = Field(default=10.0, gt=0.0, le=60.0)

    @property
    def ml_oauth_ready(self) -> bool:
        """Indica si las credenciales de Mercado Libre están cargadas y no son placeholders."""
        if not self.ml_client_id or self.ml_client_secret is None:
            return False
        secret = self.ml_client_secret.get_secret_value().strip()
        return bool(secret) and not secret.startswith("PENDIENTE_")


settings = Settings()
