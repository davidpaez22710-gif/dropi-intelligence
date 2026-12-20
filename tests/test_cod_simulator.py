from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.cod_simulator import CodSensitivityRequest
from app.services.cod_simulator_service import simulate_cod_sensitivity
from app.services.scoring import calculate_cod_unit_economics

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# 1. Precisión Decimal exacta alineada con scoring.py en 1x y soporte para combos 2x / 3x
def test_cod_simulator_decimal_precision_matches_scoring_and_combos() -> None:
    # 1x debe coincidir exactamente al centavo con scoring.calculate_cod_unit_economics
    req_1x = CodSensitivityRequest(
        units_per_order=1,
        total_sale_price_usd=Decimal("40.00"),
        unit_supplier_cost_usd=Decimal("10.50"),
        shipping_cost_usd=Decimal("5.50"),
        return_shipping_cost_usd=Decimal("5.50"),
        cod_fee_usd=Decimal("0.50"),
        target_cpa_usd=Decimal("6.00"),
        return_rate=Decimal("0.20"),
    )
    sim_1x = simulate_cod_sensitivity(req_1x)
    ref_1x = calculate_cod_unit_economics(
        projected_sale_price_usd=Decimal("40.00"),
        supplier_price_usd=Decimal("10.50"),
        worst_case_shipping_usd=Decimal("5.50"),
        shipping_source="OBSERVED_QUITO_GYE",
        return_rate=Decimal("0.20"),
        return_shipping_multiplier=Decimal("1.00"),
        cod_fees_usd=Decimal("0.50"),
        estimated_cpa_usd=Decimal("6.00"),
    )
    assert sim_1x.pre_ad_contribution_usd == ref_1x.pre_ad_contribution_usd
    assert sim_1x.expected_net_profit_usd == ref_1x.expected_net_profit_usd
    assert sim_1x.max_cpa_usd == ref_1x.max_tolerable_cpa_usd
    assert sim_1x.is_viable is True
    assert sim_1x.viability_status == "VIABLE"

    # Verificar tasa límite de devolución: M=29.00, num=29-5.5-6=17.50, den=29+5.5=34.50 => 50.72%
    assert sim_1x.max_return_rate_pct == Decimal("50.72")

    # Combos 2x y 3x con un solo flete y un solo CPA mejoran utilidad neta y break-even CPA
    sim_2x = simulate_cod_sensitivity(
        CodSensitivityRequest(
            units_per_order=2,
            total_sale_price_usd=Decimal("69.00"),
            unit_supplier_cost_usd=Decimal("10.50"),
            shipping_cost_usd=Decimal("5.50"),
            target_cpa_usd=Decimal("6.00"),
            return_rate=Decimal("0.20"),
        )
    )
    sim_3x = simulate_cod_sensitivity(
        CodSensitivityRequest(
            units_per_order=3,
            total_sale_price_usd=Decimal("95.00"),
            unit_supplier_cost_usd=Decimal("10.50"),
            shipping_cost_usd=Decimal("5.50"),
            target_cpa_usd=Decimal("6.00"),
            return_rate=Decimal("0.20"),
        )
    )
    assert sim_2x.total_supplier_cost_usd == Decimal("21.00")
    assert sim_3x.total_supplier_cost_usd == Decimal("31.50")
    assert sim_3x.expected_net_profit_usd > sim_2x.expected_net_profit_usd > sim_1x.expected_net_profit_usd
    assert sim_3x.max_cpa_usd > sim_2x.max_cpa_usd > sim_1x.max_cpa_usd


# 2. Matriz de estrés (15%, 25%, 35%, 45%) coherente y monotónicamente decreciente
def test_cod_simulator_stress_matrix_monotonic() -> None:
    res = simulate_cod_sensitivity(
        CodSensitivityRequest(
            units_per_order=1,
            total_sale_price_usd=Decimal("34.00"),
            unit_supplier_cost_usd=Decimal("9.25"),
            shipping_cost_usd=Decimal("5.20"),
            target_cpa_usd=Decimal("6.00"),
            return_rate=Decimal("0.20"),
        )
    )
    rates = [row.return_rate_pct for row in res.stress_matrix]
    assert rates == [Decimal("15.00"), Decimal("25.00"), Decimal("35.00"), Decimal("45.00")]

    profits = [row.expected_net_profit_usd for row in res.stress_matrix]
    assert profits[0] > profits[1] > profits[2] > profits[3]


# 3. Casos borde, validación 422 y escenario inviable sin división por cero
def test_cod_simulator_edge_cases_422_and_unviable_scenario(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "sim_edge.db")
    client = TestClient(app)

    # Validaciones 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "0", "unit_supplier_cost_usd": "5", "shipping_cost_usd": "5"}).status_code == 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "20", "unit_supplier_cost_usd": "-1", "shipping_cost_usd": "5"}).status_code == 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "20", "unit_supplier_cost_usd": "5", "shipping_cost_usd": "5", "units_per_order": 0}).status_code == 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "20", "unit_supplier_cost_usd": "5", "shipping_cost_usd": "5", "units_per_order": 11}).status_code == 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "20", "unit_supplier_cost_usd": "5", "shipping_cost_usd": "5", "return_rate": "0.96"}).status_code == 422
    assert client.post("/api/v1/cod-simulator/simulate", json={"total_sale_price_usd": "20", "unit_supplier_cost_usd": "5", "shipping_cost_usd": "5", "notes": "extra"}).status_code == 422

    # Escenario totalmente inviable (costo > precio) sin división por cero ni NaN/Infinity
    r_bad = client.post(
        "/api/v1/cod-simulator/simulate",
        json={
            "units_per_order": 1,
            "total_sale_price_usd": "10.00",
            "unit_supplier_cost_usd": "15.00",
            "shipping_cost_usd": "5.00",
            "return_shipping_cost_usd": "5.00",
            "target_cpa_usd": "6.00",
            "return_rate": "0.20",
        },
    )
    assert r_bad.status_code == 200, r_bad.text
    body = r_bad.json()
    assert body["is_viable"] is False
    assert body["viability_status"] == "UNVIABLE"
    assert Decimal(body["max_cpa_usd"]) == Decimal("0.00")
    assert Decimal(body["max_return_rate_pct"]) == Decimal("0.00")


# 4. Endpoint stateless NO escribe en SQLite, NO modifica dropi_score_v1 y respeta CSRF en navegador
def test_cod_simulator_stateless_no_db_writes_and_csrf_enforced_for_browser(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "sim_stateless.db")
    client = TestClient(app)

    # Sembrar 1 producto con cotización para comprobar que dropi_score_v1 no cambia
    client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                {
                    "id": 777,
                    "name": "Prod Sim Test",
                    "sku": "SKU-777",
                    "type": "SIMPLE",
                    "stock": 50,
                    "sale_price": "10.00",
                    "suggested_price": "40.00",
                    "active": True,
                    "user_id": 1001,
                    "variations": [],
                }
            ],
            "shipping_quotes": [
                {
                    "product_id": 777,
                    "city_id": 802,
                    "city_name": "QUITO",
                    "cash_on_delivery": True,
                    "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "4.50"}],
                }
            ],
        },
    )
    score_before = client.get("/api/v1/radar/opportunities?include_rejected=true").json()["opportunities"][0]["dropi_score_v1"]

    with app.state.db.connection() as conn:
        total_before = sum(
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("snapshot_runs", "products", "stock_snapshots", "shipping_quotes", "watchlist_items", "external_market_evidence", "audit_log")
        )

    # Navegador sin CSRF -> 403; con Origin válido + CSRF -> 200
    payload = {
        "units_per_order": 2,
        "total_sale_price_usd": "70.00",
        "unit_supplier_cost_usd": "10.00",
        "shipping_cost_usd": "4.50",
        "target_cpa_usd": "6.00",
        "return_rate": "0.20",
    }
    assert client.post("/api/v1/cod-simulator/simulate", headers={"Origin": "http://127.0.0.1:8000"}, json=payload).status_code == 403
    csrf = client.get("/api/v1/session/csrf").json()["csrf_token"]
    r_ok = client.post(
        "/api/v1/cod-simulator/simulate",
        headers={"Origin": "http://127.0.0.1:8000", "X-Dropi-CSRF": csrf},
        json=payload,
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["execution_mode"] == "STATELESS_SIMULATION_ONLY"

    with app.state.db.connection() as conn:
        total_after = sum(
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("snapshot_runs", "products", "stock_snapshots", "shipping_quotes", "watchlist_items", "external_market_evidence", "audit_log")
        )
    assert total_after == total_before
    score_after = client.get("/api/v1/radar/opportunities?include_rejected=true").json()["opportunities"][0]["dropi_score_v1"]
    assert score_after == score_before


# 5. Higiene UI y cero imports prohibidos en app/
def test_cod_simulator_ui_hygiene_and_zero_forbidden_imports() -> None:
    for asset in ("index.html", "app.js", "styles.css"):
        txt = (PROJECT_ROOT / "app" / "static" / asset).read_text(encoding="utf-8")
        assert "innerHTML" not in txt
        assert "http://" not in txt and "https://" not in txt

    forbidden = ("import httpx", "from httpx", "import requests", "from requests", "import subprocess", "from subprocess", "playwright", "selenium", "bs4")
    for pyf in (PROJECT_ROOT / "app").rglob("*.py"):
        content = pyf.read_text(encoding="utf-8")
        for bad in forbidden:
            assert bad not in content, f"Import prohibido '{bad}' en {pyf}"
