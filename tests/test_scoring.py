from __future__ import annotations

from decimal import Decimal
from fastapi.testclient import TestClient

from app.config import Settings
from app.services.scoring import calculate_cod_unit_economics, evaluate_gatekeeper


def test_guante_tactico_real_case_auto_discard_negative_361() -> None:
    """Caso real verificado en Fase 0: Guante Táctico a precio sugerido $10 USD da -$3.61 USD pre-pauta."""
    worst_case_shipping = max(Decimal("5.34"), Decimal("3.73"))  # Quito vs Guayaquil (GINTRACOM)
    assert worst_case_shipping == Decimal("5.34")

    financials = calculate_cod_unit_economics(
        projected_sale_price_usd=Decimal("10.00"),
        supplier_price_usd=Decimal("6.00"),
        worst_case_shipping_usd=worst_case_shipping,
        shipping_source="OBSERVED_QUITO_GYE",
        return_rate=Decimal("0.20"),
        return_shipping_multiplier=Decimal("1.00"),
        cod_fees_usd=Decimal("0.50"),
        estimated_cpa_usd=Decimal("6.00"),
    )

    assert financials.pre_ad_contribution_usd == Decimal("-3.61")
    assert financials.expected_net_profit_usd == Decimal("-9.61")
    assert financials.max_tolerable_cpa_usd == Decimal("0.00")

    gatekeeper = evaluate_gatekeeper(
        financials=financials,
        computed_total_stock=200,
        availability_status="IN_STOCK",
        cfg=Settings(),
    )
    assert gatekeeper.passed is False
    assert any("INSUFFICIENT_PRE_AD_CONTRIBUTION" in r for r in gatekeeper.rejection_reasons)
    assert any("NEGATIVE_OR_ZERO_NET_PROFIT" in r for r in gatekeeper.rejection_reasons)


def test_radar_opportunities_filters_guante_tactico_and_ranks_profitable_variable(client: TestClient) -> None:
    """Verifica ingesta + ranking COD: Guante Táctico descartado y producto VARIABLE rentable aprobado con alerta OOS."""
    payload = {
        "source": "dropi_mcp",
        "currency": "USD",
        "products": [
            {
                "id": 166565,
                "sku": "Guante Táctico",
                "name": "Guante Táctico",
                "sale_price": "6.00",
                "suggested_price": "10.00",
                "stock": 200,
                "supplier_id": 70383,
                "categories": ["Hogar", "Tecnologia"],
                "variations": [],
            },
            {
                "id": 999001,
                "sku": "ANON-SHAPER-ROOT",
                "name": "PRENDA MOLDEADORA EJEMPLO",
                "sale_price": "7.00",
                "suggested_price": None,
                "stock": 0,  # Raíz 0 en VARIABLE debe ignorarse
                "supplier_id": 9001,
                "categories": ["Moda"],
                "variations": [
                    {
                        "id": 88001,
                        "sku": "ANON-BG-L",
                        "stock": 73,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "L"}, {"name": "COLOR", "value": "BEIGE"}],
                    },
                    {
                        "id": 88002,
                        "sku": "ANON-BG-M",
                        "stock": 0,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "M"}, {"name": "COLOR", "value": "BEIGE"}],
                    },
                    {
                        "id": 88003,
                        "sku": "ANON-BG-S",
                        "stock": 0,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "S"}, {"name": "COLOR", "value": "BEIGE"}],
                    },
                    {
                        "id": 88004,
                        "sku": "ANON-BK-S",
                        "stock": 21,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "S"}, {"name": "COLOR", "value": "NEGRO"}],
                    },
                    {
                        "id": 88005,
                        "sku": "ANON-BK-M",
                        "stock": 25,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "M"}, {"name": "COLOR", "value": "NEGRO"}],
                    },
                    {
                        "id": 88006,
                        "sku": "ANON-BK-L",
                        "stock": 217,
                        "sale_price": "7.00",
                        "suggested_price": "32.00",
                        "attributes": [{"name": "TALLA", "value": "L"}, {"name": "COLOR", "value": "NEGRO"}],
                    },
                ],
            },
        ],
        "shipping_quotes": [
            {
                "product_id": 166565,
                "city_id": 802,
                "city_name": "QUITO",
                "cash_on_delivery": True,
                "carriers": [
                    {"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "5.34"},
                    {"carrier": "SERVIENTREGA", "service": "normal", "shipping_cost": "6.67"},
                ],
            },
            {
                "product_id": 166565,
                "city_id": 732,
                "city_name": "GUAYAQUIL",
                "cash_on_delivery": True,
                "carriers": [
                    {"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "3.73"},
                    {"carrier": "SERVIENTREGA", "service": "normal", "shipping_cost": "5.18"},
                ],
            },
            {
                "product_id": 999001,
                "city_id": 802,
                "city_name": "QUITO",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "5.34"}],
            },
            {
                "product_id": 999001,
                "city_id": 732,
                "city_name": "GUAYAQUIL",
                "cash_on_delivery": True,
                "carriers": [{"carrier": "GINTRACOM", "service": "normal", "shipping_cost": "3.73"}],
            },
        ],
    }

    res_ingest = client.post("/api/v1/ingest/snapshot", json=payload)
    assert res_ingest.status_code == 200

    # Solo oportunidades aprobadas
    res_radar = client.get("/api/v1/radar/opportunities")
    assert res_radar.status_code == 200
    data = res_radar.json()
    assert data["total_evaluated"] == 2
    assert data["total_passed_gatekeeper"] == 1
    assert len(data["opportunities"]) == 1

    winner = data["opportunities"][0]
    assert winner["product_id"] == 999001
    assert winner["product_type"] == "VARIABLE"
    assert winner["computed_total_stock"] == 336
    assert winner["availability_status"] == "PARTIAL_VARIANT_OOS"
    assert winner["active_variants_count"] == 4
    assert winner["total_variants_count"] == 6
    assert len(winner["oos_variants_alerts"]) == 2
    assert winner["supplier_name"] == "UNKNOWN"
    assert winner["warehouse_id"] == "UNKNOWN"
    assert winner["origin_city"] == "UNKNOWN"
    assert winner["same_warehouse_bundles_enabled"] is False
    assert Decimal(winner["dropi_score_v1"]) > Decimal("0")

    # Con include_rejected=true aparece también Guante Táctico con -$3.61 pre-pauta
    res_all = client.get("/api/v1/radar/opportunities?include_rejected=true")
    assert res_all.status_code == 200
    all_items = {item["product_id"]: item for item in res_all.json()["opportunities"]}
    guante = all_items[166565]
    assert guante["gatekeeper"]["passed"] is False
    assert Decimal(guante["financials"]["pre_ad_contribution_usd"]) == Decimal("-3.61")
    assert Decimal(guante["dropi_score_v1"]) == Decimal("0.00")


def test_full_product_oos_variable_is_rejected(client: TestClient) -> None:
    """Producto VARIABLE con todas las variantes en 0 debe marcarse FULL_PRODUCT_OOS y descartarse."""
    payload = {
        "source": "dropi_mcp",
        "products": [
            {
                "id": 555001,
                "name": "Zapatilla Agotada",
                "sale_price": "10.00",
                "suggested_price": "35.00",
                "stock": 0,
                "supplier_id": 100,
                "variations": [
                    {"id": 1, "sku": "Z-40", "stock": 0, "sale_price": "10.00", "suggested_price": "35.00", "attributes": [{"name": "TALLA", "value": "40"}]},
                    {"id": 2, "sku": "Z-41", "stock": 0, "sale_price": "10.00", "suggested_price": "35.00", "attributes": [{"name": "TALLA", "value": "41"}]},
                ],
            }
        ],
        "shipping_quotes": [
            {"product_id": 555001, "city_id": 802, "city_name": "QUITO", "carriers": [{"carrier": "GINTRACOM", "shipping_cost": "5.00"}]},
            {"product_id": 555001, "city_id": 732, "city_name": "GUAYAQUIL", "carriers": [{"carrier": "GINTRACOM", "shipping_cost": "4.00"}]},
        ],
    }
    assert client.post("/api/v1/ingest/snapshot", json=payload).status_code == 200
    res = client.get("/api/v1/radar/opportunities?include_rejected=true").json()
    item = res["opportunities"][0]
    assert item["availability_status"] == "FULL_PRODUCT_OOS"
    assert item["gatekeeper"]["passed"] is False
    assert any("FULL_PRODUCT_OOS" in r for r in item["gatekeeper"]["rejection_reasons"])


def test_unknown_shipping_returns_null_financial_metrics_never_fictitious_margin(client: TestClient) -> None:
    """Producto sin flete (UNKNOWN_SHIPPING) debe devolver null en métricas COD dependientes del transporte."""
    payload = {
        "source": "dropi_mcp",
        "products": [
            {
                "id": 777001,
                "name": "Producto Sin Cotizacion Flete",
                "sale_price": "10.00",
                "suggested_price": "60.00",
                "stock": 100,
                "supplier_id": 500,
                "variations": [],
            }
        ],
        "shipping_quotes": [],
    }
    assert client.post("/api/v1/ingest/snapshot", json=payload).status_code == 200
    res = client.get("/api/v1/radar/opportunities?include_rejected=true").json()
    item = res["opportunities"][0]
    fin = item["financials"]

    assert fin["shipping_source"] == "UNKNOWN"
    assert fin["worst_case_shipping_usd"] is None
    assert fin["return_shipping_usd"] is None
    assert fin["pre_ad_contribution_usd"] is None
    assert fin["expected_net_profit_usd"] is None
    assert fin["expected_net_margin_ratio"] is None
    assert fin["max_tolerable_cpa_usd"] is None
    assert item["gatekeeper"]["passed"] is False
    assert any("UNKNOWN_SHIPPING" in r for r in item["gatekeeper"]["rejection_reasons"])
    assert Decimal(item["dropi_score_v1"]) == Decimal("0.00")
