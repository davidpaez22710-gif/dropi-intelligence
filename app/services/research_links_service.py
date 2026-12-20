from __future__ import annotations

import re
from urllib.parse import quote, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict

ALLOWED_RESEARCH_DOMAINS: frozenset[str] = frozenset(
    {
        "listado.mercadolibre.com.ec",
        "www.facebook.com",
        "www.tiktok.com",
        "ads.tiktok.com",
        "trends.google.com",
    }
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_DISALLOWED_QUERY_CHARS_RE = re.compile(r"[^\w\sÁÉÍÓÚáéíóúÑñÜü\-]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_SLUG_SEP_RE = re.compile(r"[\s_]+")


class ResearchLinksBundle(BaseModel):
    """Enlaces preparados HITL para investigación manual en fuentes públicas de Ecuador."""

    model_config = ConfigDict(extra="forbid")

    sanitized_query: str
    mercadolibre_ec: str
    meta_ad_library_ec: str
    tiktok_search: str
    tiktok_creative_center: str
    google_trends_ec_30d: str
    google_trends_ec_90d: str


def sanitize_research_query(raw_name: str, *, max_length: int = 80) -> str:
    """Sanitiza determinísticamente un nombre de producto Dropi para búsquedas públicas."""
    if not isinstance(raw_name, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw_name)
    cleaned = _DISALLOWED_QUERY_CHARS_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned


def validate_research_url(url: str) -> str:
    """Valida estrictamente esquema https://, ausencia de credenciales y dominio en allowlist."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL de investigación vacía.")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https":
        raise ValueError(f"Esquema no permitido en URL de investigación: '{parts.scheme}'.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("Credenciales embebidas prohibidas en URL de investigación.")
    hostname = (parts.hostname or "").lower()
    if hostname not in ALLOWED_RESEARCH_DOMAINS:
        raise ValueError(f"Dominio no permitido en URL de investigación: '{hostname}'.")
    return url.strip()


def build_ecuador_research_links(raw_query: str) -> ResearchLinksBundle:
    """Construye y valida enlaces HITL multifuente para Ecuador (librería estándar pura)."""
    q = sanitize_research_query(raw_query)

    # Mercado Libre Ecuador: listado público por slug limpio
    slug = _SLUG_SEP_RE.sub("-", q.lower()).strip("-")
    ml_url = (
        f"https://listado.mercadolibre.com.ec/{quote(slug, safe='-')}"
        if slug
        else "https://listado.mercadolibre.com.ec/"
    )

    # Meta Ad Library: anuncios activos en Ecuador (country=EC)
    meta_params = urlencode(
        {
            "active_status": "active",
            "ad_type": "all",
            "country": "EC",
            "q": q,
            "search_type": "keyword_unordered",
        }
    )
    meta_url = f"https://www.facebook.com/ads/library/?{meta_params}"

    # TikTok búsqueda pública y TikTok Creative Center (Ecuador)
    tt_search_url = f"https://www.tiktok.com/search?{urlencode({'q': q})}"
    tt_cc_url = (
        "https://ads.tiktok.com/business/creativecenter/inspiration/topads/pc/en?"
        + urlencode({"region": "EC", "keyword": q})
    )

    # Google Trends Ecuador (ventanas independientes de 30 y 90 días)
    gt_30d_url = "https://trends.google.com/trends/explore?" + urlencode(
        {"date": "today 1-m", "geo": "EC", "q": q}
    )
    gt_90d_url = "https://trends.google.com/trends/explore?" + urlencode(
        {"date": "today 3-m", "geo": "EC", "q": q}
    )

    return ResearchLinksBundle(
        sanitized_query=q,
        mercadolibre_ec=validate_research_url(ml_url),
        meta_ad_library_ec=validate_research_url(meta_url),
        tiktok_search=validate_research_url(tt_search_url),
        tiktok_creative_center=validate_research_url(tt_cc_url),
        google_trends_ec_30d=validate_research_url(gt_30d_url),
        google_trends_ec_90d=validate_research_url(gt_90d_url),
    )
