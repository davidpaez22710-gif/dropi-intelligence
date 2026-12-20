from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.phase2b import format_canonical_utc
from app.services.research_links_service import (
    ALLOWED_RESEARCH_DOMAINS,
    build_ecuador_research_links,
    sanitize_research_query,
    validate_research_url,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _setup_client(tmp_path: Path, name: str = "hitl_links.db") -> tuple[TestClient, dict[str, str]]:
    app = create_app(db_path=tmp_path / name)
    client = TestClient(app)
    csrf = client.get("/api/v1/session/csrf").json()["csrf_token"]
    return client, {"X-Dropi-CSRF": csrf}


def _seed_watchlist_product(client: TestClient, pid: int, name: str) -> None:
    r = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                {
                    "id": pid,
                    "name": name,
                    "sku": f"SKU-{pid}",
                    "type": "SIMPLE",
                    "stock": 90,
                    "sale_price": "10.00",
                    "suggested_price": "38.00",
                    "active": True,
                    "user_id": 1001,
                    "variations": [],
                }
            ],
            "shipping_quotes": [
                {
                    "product_id": pid,
                    "city_id": 802,
                    "city_name": "QUITO",
                    "cash_on_delivery": True,
                    "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "4.50"}],
                },
                {
                    "product_id": pid,
                    "city_id": 732,
                    "city_name": "GUAYAQUIL",
                    "cash_on_delivery": True,
                    "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "5.00"}],
                },
            ],
        },
    )
    assert r.status_code == 200, r.text
    w = client.post(f"/api/v1/watchlist/{pid}", json={"priority": "MEDIUM", "watch_reason": "MANUAL_REVIEW"})
    assert w.status_code == 200, w.text


# 1. Sanitización de nombres sucios de Dropi y codificación correcta de URLs
def test_sanitize_dirty_dropi_names_and_encode_all_ecuador_urls() -> None:
    dirty = "  REGLA\r\n\tELECTRÓNICA!!!   @@@   MULTIFUNCIÓN ### 2026 " + ("X" * 120)
    sanitized = sanitize_research_query(dirty)
    assert "\r" not in sanitized and "\n" not in sanitized and "\t" not in sanitized
    assert "!" not in sanitized and "@" not in sanitized and "#" not in sanitized
    assert "  " not in sanitized
    assert len(sanitized) <= 80

    bundle = build_ecuador_research_links("  Lámpara\tTáctil!!  USB  ")
    assert bundle.sanitized_query == "Lámpara Táctil USB"

    urls = [
        bundle.mercadolibre_ec,
        bundle.meta_ad_library_ec,
        bundle.tiktok_search,
        bundle.tiktok_creative_center,
        bundle.google_trends_ec_30d,
        bundle.google_trends_ec_90d,
    ]
    for u in urls:
        parts = urlsplit(u)
        assert parts.scheme == "https"
        assert (parts.hostname or "").lower() in ALLOWED_RESEARCH_DOMAINS

    # Verificar parámetros Ecuador exactos
    meta_qs = parse_qs(urlsplit(bundle.meta_ad_library_ec).query)
    assert meta_qs["country"] == ["EC"]
    assert meta_qs["active_status"] == ["active"]
    assert meta_qs["q"] == ["Lámpara Táctil USB"]

    gt30_qs = parse_qs(urlsplit(bundle.google_trends_ec_30d).query)
    gt90_qs = parse_qs(urlsplit(bundle.google_trends_ec_90d).query)
    assert gt30_qs["geo"] == ["EC"] and gt30_qs["date"] == ["today 1-m"]
    assert gt90_qs["geo"] == ["EC"] and gt90_qs["date"] == ["today 3-m"]

    ttcc_qs = parse_qs(urlsplit(bundle.tiktok_creative_center).query)
    assert ttcc_qs["region"] == ["EC"]


# 2. Allowlist estricto de esquema https:// y dominios permitidos
def test_validate_research_url_enforces_https_and_domain_allowlist() -> None:
    with pytest.raises(ValueError):
        validate_research_url("http://listado.mercadolibre.com.ec/lampara")
    with pytest.raises(ValueError):
        validate_research_url("javascript:alert(1)")
    with pytest.raises(ValueError):
        validate_research_url("https://user:pass@listado.mercadolibre.com.ec/lampara")
    with pytest.raises(ValueError):
        validate_research_url("https://evil.example.com/search?q=test")
    assert validate_research_url("https://trends.google.com/trends/explore?geo=EC&q=test").startswith("https://")


# 3, 4 y 5. Watchlist/research-links NO escriben en SQLite; registro HITL conserva contratos Fase 2B y dropi_score_v1 intacto
def test_research_links_zero_db_writes_and_phase2b_contracts_and_frozen_score(tmp_path: Path) -> None:
    client, headers = _setup_client(tmp_path, "hitl_flow.db")
    _seed_watchlist_product(client, 195200, "REGLA ELECTRÓNICA DIGITAL MULTIFUNCIÓN")

    wl_before = client.get("/api/v1/watchlist").json()
    mv_before = client.get("/api/v1/watchlist/market-validation").json()
    score_before = mv_before["items"][0]["dropi_score_v1"]
    assert wl_before["items"][0]["research_links"]["sanitized_query"] == "REGLA ELECTRÓNICA DIGITAL MULTIFUNCIÓN"
    assert mv_before["items"][0]["research_links"]["google_trends_ec_30d"].startswith("https://trends.google.com/")

    # Consultar endpoint stateless /api/v1/research-links NO crea ni modifica registros en SQLite
    r_links = client.get("/api/v1/research-links", params={"q": "regla digital"})
    assert r_links.status_code == 200
    assert r_links.json()["sanitized_query"] == "regla digital"

    ev_hist_before = client.get("/api/v1/products/195200/external-evidence").json()
    assert len(ev_hist_before["history"]) == 0
    assert ev_hist_before["assessment"]["market_validation_status"] == "INSUFFICIENT_EVIDENCE"

    # Registro manual HITL usando exactamente los contratos congelados de Fase 2B (incluyendo valor 0 y supersesión)
    now = datetime.now(timezone.utc)
    r1 = client.post(
        "/api/v1/products/195200/external-evidence",
        headers=headers,
        json={
            "source_type": "META_ADS_LIBRARY_HITL",
            "observation_type": "AD_ACTIVITY",
            "source_url": "https://www.facebook.com/ads/library/?country=EC&q=regla",
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=2)),
            "active_ads_count": 0,
        },
    )
    assert r1.status_code == 200, r1.text
    a1 = client.get("/api/v1/products/195200/external-evidence").json()["assessment"]
    assert a1["market_validation_status"] == "EXTERNAL_EVIDENCE_OBSERVED"
    assert a1["external_demand_status"] == "NO_EVIDENCE"
    assert a1["demand_evidence_quality"] == "NONE"

    # Segunda observación sustituye a la primera (SUPERSEDED)
    r2 = client.post(
        "/api/v1/products/195200/external-evidence",
        headers=headers,
        json={
            "source_type": "META_ADS_LIBRARY_HITL",
            "observation_type": "AD_ACTIVITY",
            "source_url": "https://www.facebook.com/ads/library/?country=EC&q=regla",
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=1)),
            "active_ads_count": 5,
        },
    )
    assert r2.status_code == 200, r2.text

    # dropi_score_v1 y Gatekeeper permanecen 100% inalterados
    mv_after = client.get("/api/v1/watchlist/market-validation").json()
    assert mv_after["items"][0]["dropi_score_v1"] == score_before
    assert mv_after["items"][0]["gatekeeper_passed"] is True
    assert mv_after["items"][0]["external_market_assessment"]["external_demand_status"] == "AD_ACTIVITY_ONLY"


# 6. Verificación estática de UI y seguridad (noopener noreferrer, cero innerHTML, cero CDN, cero imports prohibidos)
def test_hitl_ui_security_hygiene_and_zero_forbidden_imports() -> None:
    app_js = (PROJECT_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    index_html = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    styles_css = (PROJECT_ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")

    assert 'rel = "noopener noreferrer"' in app_js
    assert 'target = "_blank"' in app_js
    for txt in (app_js, index_html, styles_css):
        assert "innerHTML" not in txt
        assert "http://" not in txt and "https://" not in txt

    forbidden = (
        "import httpx",
        "from httpx",
        "import requests",
        "from requests",
        "import subprocess",
        "from subprocess",
        "playwright",
        "selenium",
        "bs4",
    )
    for py_file in (PROJECT_ROOT / "app").rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for bad in forbidden:
            assert bad not in content, f"Import prohibido '{bad}' en {py_file}"
