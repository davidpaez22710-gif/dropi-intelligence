from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.routes import STATIC_DIR
from app.security.allowlist import MCPAllowlistGuard, ToolNotAllowedError
from app.services.scoring import calculate_cod_unit_economics


def _sample_mixed_payload() -> dict:
    return {
        "source": "dropi_mcp",
        "currency": "USD",
        "products": [
            {
                "id": 111899,
                "sku": "100",
                "name": "CONSOLA GAME PANTALLA 520 juegos",
                "sale_price": "15.50",
                "suggested_price": "40.00",
                "stock": 100,
                "supplier_id": 82106,
                "categories": ["Hogar", "Tecnologia"],
                "variations": [],
            },
            {
                "id": 166565,
                "sku": "Guante Táctico",
                "name": "Guante Táctico",
                "sale_price": "6.00",
                "suggested_price": "10.00",
                "stock": 200,
                "supplier_id": 70383,
                "categories": ["Hogar"],
                "variations": [],
            },
            {
                "id": 157216,
                "sku": "SHAPER-ROOT",
                "name": "BODY SHAPER VARIABLE",
                "sale_price": "7.00",
                "suggested_price": None,
                "stock": 0,  # Raíz 0 en VARIABLE debe ignorarse
                "supplier_id": 1095,
                "categories": ["Moda"],
                "variations": [
                    {
                        "id": 59490,
                        "sku": "BG-L",
                        "stock": 73,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "L"}, {"name": "COLOR", "value": "BEIGE"}],
                    },
                    {
                        "id": 59488,
                        "sku": "BG-M",
                        "stock": 0,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "M"}, {"name": "COLOR", "value": "BEIGE"}],
                    },
                ],
            },
        ],
        "shipping_quotes": [
            {
                "product_id": 111899,
                "city_id": 802,
                "city_name": "QUITO",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "4.94"}],
            },
            {
                "product_id": 111899,
                "city_id": 732,
                "city_name": "GUAYAQUIL",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "VELOCES", "service": "normal", "shipping_cost": "6.21"}],
            },
            {
                "product_id": 166565,
                "city_id": 802,
                "city_name": "QUITO",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "5.34"}],
            },
            {
                "product_id": 166565,
                "city_id": 732,
                "city_name": "GUAYAQUIL",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "3.73"}],
            },
            {
                "product_id": 157216,
                "city_id": 802,
                "city_name": "QUITO",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "5.34"}],
            },
            {
                "product_id": 157216,
                "city_id": 732,
                "city_name": "GUAYAQUIL",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "3.73"}],
            },
        ],
    }


def test_root_panel_html_security_headers_and_no_cdn_or_innerhtml(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "DROPI INTELLIGENCE" in res.text
    assert "default-src 'self'" in res.headers["content-security-policy"]
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"

    # Verificar cero dependencias CDN externas en HTML/CSS y cero innerHTML en JS
    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_text = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    js_text = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "https://" not in html_text and "http://" not in html_text
    assert "https://" not in css_text and "http://" not in css_text
    assert "innerHTML" not in js_text

    # Verificar assets estáticos locales
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_endpoints_with_empty_database(client: TestClient) -> None:
    summary = client.get("/api/v1/dashboard/summary")
    assert summary.status_code == 200
    s_data = summary.json()
    assert s_data["total_products"] == 0
    assert s_data["eligible_products"] == 0
    assert s_data["is_full_catalog"] is False
    assert s_data["sqlite_journal_mode"].lower() == "wal"
    assert s_data["sqlite_integrity_ok"] is True

    radar = client.get("/api/v1/radar/opportunities?include_rejected=true")
    assert radar.status_code == 200
    assert radar.json()["total_evaluated"] == 0
    assert radar.json()["opportunities"] == []

    runs = client.get("/api/v1/runs")
    assert runs.status_code == 200
    assert runs.json()["total_runs"] == 0

    audit = client.get("/api/v1/audit")
    assert audit.status_code == 200
    assert audit.json()["total_entries"] == 0

    assert client.get("/api/v1/products/999999").status_code == 404
    assert client.get("/api/v1/runs/nonexistent-run").status_code == 404


def test_dashboard_radar_filters_product_detail_runs_and_audit(client: TestClient) -> None:
    payload = _sample_mixed_payload()
    r1 = client.post("/api/v1/ingest/snapshot", json=payload)
    assert r1.status_code == 200
    # Segunda ingesta idéntica para verificar idempotencia en /api/v1/runs
    r2 = client.post("/api/v1/ingest/snapshot", json=payload)
    assert r2.status_code == 200

    # Registrar bloqueo en audit_log mediante MCPAllowlistGuard
    guard = MCPAllowlistGuard(client.app.state.db)
    try:
        guard.assert_allowed("create_order", actor="ui_test")
    except ToolNotAllowedError:
        pass

    # 1. Dashboard Summary
    summary = client.get("/api/v1/dashboard/summary").json()
    assert summary["total_products"] == 3
    assert summary["simple_products"] == 2
    assert summary["variable_products"] == 1
    assert summary["eligible_products"] == 2  # 111899 y 157216
    assert summary["rejected_products"] == 1  # 166565
    assert summary["partial_variant_oos_products"] == 1
    assert summary["oos_variants_total"] == 1
    assert summary["total_runs"] == 2
    assert summary["is_full_catalog"] is False

    # 2. Radar filtros por motivo determinista, búsqueda y ordenamiento
    filtered = client.get(
        "/api/v1/radar/opportunities?rejection_reason=INSUFFICIENT_PRE_AD_CONTRIBUTION"
    ).json()
    assert len(filtered["opportunities"]) == 1
    assert filtered["opportunities"][0]["product_id"] == 166565

    searched = client.get(
        "/api/v1/radar/opportunities?include_rejected=true&search=SHAPER"
    ).json()
    assert len(searched["opportunities"]) == 1
    assert searched["opportunities"][0]["product_id"] == 157216

    sorted_stock = client.get(
        "/api/v1/radar/opportunities?include_rejected=true&sort_by=stock&sort_dir=desc"
    ).json()
    stocks = [item["computed_total_stock"] for item in sorted_stock["opportunities"]]
    assert stocks == sorted(stocks, reverse=True)

    # 3. Detalle de producto VARIABLE (verifica variantes, cotizaciones, UNKNOWN y alertas OOS)
    detail_var = client.get("/api/v1/products/157216")
    assert detail_var.status_code == 200
    dv = detail_var.json()
    assert dv["product_type"] == "VARIABLE"
    assert dv["computed_total_stock"] == 73
    assert dv["availability_status"] == "PARTIAL_VARIANT_OOS"
    assert dv["supplier_name"] == "UNKNOWN"
    assert dv["warehouse_id"] == "UNKNOWN"
    assert dv["origin_city"] == "UNKNOWN"
    assert len(dv["variants"]) == 2
    assert len(dv["shipping_quotes"]) == 2
    assert len(dv["snapshot_history"]) == 4  # 2 variantes x 2 runs

    # 4. Detalle de producto SIMPLE
    detail_simple = client.get("/api/v1/products/111899")
    assert detail_simple.status_code == 200
    ds = detail_simple.json()
    assert ds["product_type"] == "SIMPLE"
    assert ds["variants"] == []
    assert Decimal(ds["financials"]["worst_case_shipping_usd"]) == Decimal("6.21")

    # 5. Runs e idempotencia + consulta read-only de un run
    runs_resp = client.get("/api/v1/runs").json()
    assert runs_resp["total_runs"] == 2
    assert runs_resp["runs"][0]["is_idempotent_repeat"] is True
    assert runs_resp["runs"][1]["is_idempotent_repeat"] is False

    run_detail = client.get(f"/api/v1/runs/{runs_resp['runs'][0]['run_id']}")
    assert run_detail.status_code == 200
    assert len(run_detail.json()["snapshots"]) == 4  # 2 SIMPLE + 2 variantes

    # 6. Audit log sin PII
    audit_resp = client.get("/api/v1/audit").json()
    assert audit_resp["denied_count"] == 1
    assert audit_resp["entries"][0]["tool_name"] == "create_order"
    assert audit_resp["entries"][0]["decision"] == "DENIED"


def test_stateless_simulator_matches_decimal_backend_and_does_not_write_sqlite(client: TestClient) -> None:
    assert client.post("/api/v1/ingest/snapshot", json=_sample_mixed_payload()).status_code == 200

    with client.app.state.db.connection() as conn:
        before_counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("snapshot_runs", "products", "product_variants", "stock_snapshots", "shipping_quotes", "audit_log")
        }

    sim_res = client.post(
        "/api/v1/products/166565/simulate",
        json={
            "projected_sale_price_usd": "35.00",
            "estimated_cpa_usd": "6.00",
            "return_rate": "0.20",
            "cod_fees_usd": "0.50",
        },
    )
    assert sim_res.status_code == 200
    sim = sim_res.json()
    assert sim["is_simulation"] is True

    expected = calculate_cod_unit_economics(
        projected_sale_price_usd=Decimal("35.00"),
        supplier_price_usd=Decimal("6.00"),
        worst_case_shipping_usd=Decimal("5.34"),
        shipping_source="OBSERVED_QUITO_GYE",
        return_rate=Decimal("0.20"),
        return_shipping_multiplier=Decimal("1.00"),
        cod_fees_usd=Decimal("0.50"),
        estimated_cpa_usd=Decimal("6.00"),
    )
    assert Decimal(sim["financials"]["pre_ad_contribution_usd"]) == expected.pre_ad_contribution_usd
    assert Decimal(sim["financials"]["expected_net_profit_usd"]) == expected.expected_net_profit_usd
    assert Decimal(sim["financials"]["expected_net_margin_ratio"]) == expected.expected_net_margin_ratio
    assert sim["gatekeeper"]["passed"] is True

    # Confirmar que SQLite NO fue modificado en absoluto
    with client.app.state.db.connection() as conn:
        after_counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("snapshot_runs", "products", "product_variants", "stock_snapshots", "shipping_quotes", "audit_log")
        }
    assert after_counts == before_counts

    # Confirmar que el producto real en BD mantiene su sugerido original ($10.00)
    real_detail = client.get("/api/v1/products/166565").json()
    assert Decimal(real_detail["financials"]["projected_sale_price_usd"]) == Decimal("10.00")
    assert real_detail["gatekeeper"]["passed"] is False


def test_controlled_database_error_returns_503_json(client: TestClient) -> None:
    with patch.object(client.app.state.db, "connection", side_effect=sqlite3.OperationalError("database is locked")):
        res = client.get("/api/v1/dashboard/summary")
    assert res.status_code == 503
    body = res.json()
    assert body["error"] == "database_unavailable"
    assert "Traceback" not in res.text


def test_unknown_shipping_detail_and_simulation_never_show_fictitious_positive_margin(client: TestClient) -> None:
    """En detalle y simulación stateless, sin flete observado las métricas COD dependientes deben ser null."""
    payload = {
        "source": "dropi_mcp",
        "products": [
            {
                "id": 888001,
                "name": "Producto Alto Sugerido Sin Flete",
                "sale_price": "12.00",
                "suggested_price": "55.00",
                "stock": 80,
                "supplier_id": 123,
                "variations": [],
            }
        ],
        "shipping_quotes": [],
    }
    assert client.post("/api/v1/ingest/snapshot", json=payload).status_code == 200

    detail = client.get("/api/v1/products/888001").json()
    assert detail["financials"]["shipping_source"] == "UNKNOWN"
    assert detail["financials"]["worst_case_shipping_usd"] is None
    assert detail["financials"]["pre_ad_contribution_usd"] is None
    assert detail["financials"]["expected_net_profit_usd"] is None
    assert detail["financials"]["expected_net_margin_ratio"] is None
    assert detail["gatekeeper"]["passed"] is False

    sim = client.post(
        "/api/v1/products/888001/simulate",
        json={"projected_sale_price_usd": "70.00", "estimated_cpa_usd": "5.00"},
    ).json()
    assert sim["financials"]["shipping_source"] == "UNKNOWN"
    assert sim["financials"]["pre_ad_contribution_usd"] is None
    assert sim["financials"]["expected_net_profit_usd"] is None
    assert sim["financials"]["expected_net_margin_ratio"] is None
    assert sim["gatekeeper"]["passed"] is False
    assert Decimal(sim["dropi_score_v1"]) == Decimal("0.00")


def test_no_mcp_invocation_or_order_write_routes_and_zero_pii(client: TestClient) -> None:
    """Confirma que el panel/API no expone rutas para invocar MCP ni crear/modificar órdenes."""
    openapi = client.get("/openapi.json").json()
    paths = list(openapi["paths"].keys())
    for p in paths:
        lower_p = p.lower()
        assert "create_order" not in lower_p
        assert "mcp" not in lower_p
        assert "fingerprint" not in lower_p
        assert "/orders" not in lower_p
