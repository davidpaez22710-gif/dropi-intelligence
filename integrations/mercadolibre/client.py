from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

import httpx
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.config import Settings, settings as default_settings

_ITEM_ID_RE = re.compile(r"^[A-Z]{3}\d{5,20}$")
_SITE_ID_RE = re.compile(r"^[A-Z]{3}$")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")


class MLApiError(RuntimeError):
    """Error controlado al consultar la API de lectura de Mercado Libre."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class MLUserSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = Field(..., ge=1)
    nickname: str = ""
    site_id: str | None = None


class MLListingItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=4)
    title: str = ""
    price: Decimal | None = Field(default=None, ge=0)
    currency_id: str | None = None
    seller_id: int | None = Field(default=None, ge=1)
    permalink: AnyHttpUrl | None = None
    condition: str | None = None
    available_quantity: int | None = Field(default=None, ge=0)
    sold_quantity: int | None = Field(default=None, ge=0)

    @field_validator("price", mode="before")
    @classmethod
    def _parse_decimal_price(cls, value: Any) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("price no puede ser booleano.")
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("price inválido.") from exc
        if not parsed.is_finite():
            raise ValueError("price debe ser finito.")
        return parsed

    @classmethod
    def from_ml_payload(cls, payload: dict[str, Any]) -> "MLListingItem":
        seller = payload.get("seller")
        seller_id = payload.get("seller_id")
        if seller_id is None and isinstance(seller, dict):
            seller_id = seller.get("id")
        normalized = dict(payload)
        normalized["seller_id"] = seller_id
        return cls.model_validate(normalized)


class MLSearchResult(BaseModel):
    site_id: str
    query: str
    total_results: int = Field(..., ge=0)
    offset: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    items: list[MLListingItem] = Field(default_factory=list)


class MLMarketSnapshot(BaseModel):
    """Resumen determinista de una muestra de búsqueda para análisis previo (sin escritura en DB)."""

    site_id: str
    query: str
    observed_at_utc: str
    total_reported_listings: int = Field(..., ge=0)
    sample_listings_count: int = Field(..., ge=0)
    unique_sellers_in_sample: int = Field(..., ge=0)
    currency_ids_in_sample: list[str] = Field(default_factory=list)
    usd_prices_count: int = Field(..., ge=0)
    min_price_usd: Decimal | None = None
    median_price_usd: Decimal | None = None
    max_price_usd: Decimal | None = None
    price_dispersion_ratio: Decimal | None = None
    price_conflict_flag: bool = False


def summarize_search_result(
    result: MLSearchResult,
    *,
    price_conflict_ratio_threshold: Decimal = Decimal("1.50"),
    observed_at_utc: datetime | None = None,
) -> MLMarketSnapshot:
    """Calcula métricas de referencia sobre la muestra sin mezclar monedas."""
    ts = observed_at_utc or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    observed_str = ts.strftime("%Y-%m-%dT%H:%M:%SZ")

    sellers = {item.seller_id for item in result.items if item.seller_id is not None}
    currencies = sorted(
        {item.currency_id.upper() for item in result.items if item.currency_id}
    )
    usd_prices = [
        item.price
        for item in result.items
        if item.currency_id
        and item.currency_id.upper() == "USD"
        and item.price is not None
        and item.price > 0
    ]

    min_usd: Decimal | None = None
    median_usd: Decimal | None = None
    max_usd: Decimal | None = None
    dispersion: Decimal | None = None
    conflict = False

    if usd_prices:
        sorted_prices = sorted(usd_prices)
        raw_min = sorted_prices[0]
        raw_max = sorted_prices[-1]
        n = len(sorted_prices)
        mid = n // 2
        if n % 2 == 1:
            raw_median = sorted_prices[mid]
        else:
            raw_median = (sorted_prices[mid - 1] + sorted_prices[mid]) / Decimal("2")

        min_usd = raw_min.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        median_usd = raw_median.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        max_usd = raw_max.quantize(_TWO_DP, rounding=ROUND_HALF_UP)

        if len(sorted_prices) >= 2 and raw_min > 0:
            raw_ratio = raw_max / raw_min
            dispersion = raw_ratio.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
            conflict = raw_ratio > price_conflict_ratio_threshold

    return MLMarketSnapshot(
        site_id=result.site_id,
        query=result.query,
        observed_at_utc=observed_str,
        total_reported_listings=result.total_results,
        sample_listings_count=len(result.items),
        unique_sellers_in_sample=len(sellers),
        currency_ids_in_sample=currencies,
        usd_prices_count=len(usd_prices),
        min_price_usd=min_usd,
        median_price_usd=median_usd,
        max_price_usd=max_usd,
        price_dispersion_ratio=dispersion,
        price_conflict_flag=conflict,
    )


class MercadoLibreReadClient:
    """Cliente HTTP de solo lectura para Mercado Libre Ecuador (aislado fuera de app/)."""

    def __init__(
        self,
        cfg: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._cfg = cfg or default_settings
        self._transport = transport
        base_str = str(self._cfg.ml_api_base_url).rstrip("/")
        if not base_str.startswith("https://"):
            raise ValueError("ml_api_base_url debe usar HTTPS.")
        if not _SITE_ID_RE.match(self._cfg.ml_site_id):
            raise ValueError("ml_site_id inválido.")
        self._base_url = base_str

    def _build_headers(self, access_token: SecretStr | None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if access_token is not None:
            raw_token = access_token.get_secret_value().strip()
            if not raw_token or any(ch.isspace() for ch in raw_token):
                raise ValueError("access_token inválido.")
            headers["Authorization"] = f"Bearer {raw_token}"
        return headers

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        access_token: SecretStr | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/"):
            raise ValueError("path debe iniciar con '/'.")
        url = f"{self._base_url}{path}"
        headers = self._build_headers(access_token)

        try:
            async with httpx.AsyncClient(
                timeout=self._cfg.ml_api_timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise MLApiError(
                f"Error de red al consultar Mercado Libre: {type(exc).__name__}"
            ) from exc

        if response.status_code != 200:
            retry_after: int | None = None
            raw_retry = response.headers.get("Retry-After", "").strip()
            if response.status_code == 429 and raw_retry.isdigit():
                retry_after = int(raw_retry)
            raise MLApiError(
                f"Mercado Libre respondió HTTP {response.status_code}.",
                status_code=response.status_code,
                retry_after_seconds=retry_after,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise MLApiError("Respuesta JSON inválida desde Mercado Libre.") from exc
        if not isinstance(data, dict):
            raise MLApiError("Formato de respuesta inesperado desde Mercado Libre.")
        return data

    async def get_current_user(self, access_token: SecretStr) -> MLUserSummary:
        """Smoke test de solo lectura contra /users/me para validar el token OAuth."""
        data = await self._get_json("/users/me", access_token=access_token)
        try:
            return MLUserSummary.model_validate(data)
        except Exception as exc:
            raise MLApiError("Respuesta inválida de /users/me.") from exc

    async def search_listings(
        self,
        query: str,
        *,
        limit: int = 20,
        offset: int = 0,
        access_token: SecretStr | None = None,
    ) -> MLSearchResult:
        """Consulta publicaciones por término en el site configurado (default: MEC)."""
        cleaned = query.strip()
        if not cleaned or len(cleaned) > 120 or any(ord(c) < 32 for c in cleaned):
            raise ValueError("query debe tener entre 1 y 120 caracteres sin control.")
        if isinstance(limit, bool) or not (1 <= limit <= 50):
            raise ValueError("limit debe estar entre 1 y 50.")
        if isinstance(offset, bool) or not (0 <= offset <= 1000):
            raise ValueError("offset debe estar entre 0 y 1000.")

        site_id = self._cfg.ml_site_id
        data = await self._get_json(
            f"/sites/{site_id}/search",
            params={"q": cleaned, "limit": limit, "offset": offset},
            access_token=access_token,
        )

        raw_results = data.get("results", [])
        if not isinstance(raw_results, list):
            raise MLApiError("Campo 'results' inválido en búsqueda de Mercado Libre.")

        items: list[MLListingItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            try:
                items.append(MLListingItem.from_ml_payload(entry))
            except Exception as exc:
                raise MLApiError("Item inválido recibido en búsqueda de Mercado Libre.") from exc

        paging = data.get("paging")
        raw_total = paging.get("total") if isinstance(paging, dict) else None
        total = (
            raw_total
            if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0
            else len(items)
        )

        return MLSearchResult(
            site_id=site_id,
            query=cleaned,
            total_results=total,
            offset=offset,
            limit=limit,
            items=items,
        )

    async def get_item(
        self,
        item_id: str,
        *,
        access_token: SecretStr | None = None,
    ) -> MLListingItem:
        """Consulta el detalle de un ítem específico validando su identificador."""
        cleaned_id = item_id.strip().upper()
        if not _ITEM_ID_RE.match(cleaned_id):
            raise ValueError("item_id inválido (ej. esperado: MEC123456789).")
        data = await self._get_json(f"/items/{cleaned_id}", access_token=access_token)
        try:
            return MLListingItem.from_ml_payload(data)
        except Exception as exc:
            raise MLApiError("Detalle de item inválido desde Mercado Libre.") from exc