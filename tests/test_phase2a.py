from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.database import Database
from app.main import create_app
from app.schemas.dropi import SnapshotIngestRequest
from app.services.ingest_service import IngestService, compute_payload_sha256

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS_DIR = PROJECT_ROOT / "data" / "snapshots"


def _make_client(tmp_path: Path, name: str = "phase2a.db") -> tuple[TestClient, Database]:
    db_path = tmp_path / name
    app = create_app(db_path=db_path)
    return TestClient(app), app.state.db


def _simple_product(pid: int, name: str = "Prod Simple", stock: int = 50, sale_price: str = "10.00", suggested_price: str = "30.00") -> dict:
    return {
        "id": pid,
        "name": name,
        "sku": f"SKU-{pid}",
        "type": "SIMPLE",
        "stock": stock,
        "sale_price": sale_price,
        "suggested_price": suggested_price,
        "active": True,
        "user_id": 1001,
        "variations": [],
    }


def _variable_product(pid: int, name: str, variations: list[dict], sale_price: str = "12.00", suggested_price: str = "35.00") -> dict:
    return {
        "id": pid,
        "name": name,
        "sku": f"SKU-{pid}",
        "type": "VARIABLE",
        "stock": 0,
        "sale_price": sale_price,
        "suggested_price": suggested_price,
        "active": True,
        "user_id": 1002,
        "variations": variations,
    }


def _quote(pid: int, city_id: int, cost: str = "5.50", *, variant_id: int | None = None, captured_at_utc: str | None = None) -> dict:
    q: dict = {
        "product_id": pid,
        "city_id": city_id,
        "city_name": "QUITO" if city_id == 802 else "GUAYAQUIL",
        "cash_on_delivery": True,
        "carriers": [
            {
                "carrier": "SERVIENTREGA",
                "service": "normal",
                "shipping_cost": cost,
            }
        ],
    }
    if variant_id is not None:
        q["variant_id"] = variant_id
    if captured_at_utc is not None:
        q["captured_at_utc"] = captured_at_utc
    return q


def _capture_metadata(
    *,
    order_by: str = "id",
    order_type: str = "asc",
    page_size: int = 25,
    categories: list[dict] | None = None,
    retries_affecting_integrity: int = 0,
) -> dict:
    return {
        "procedure_version": "f2a-test-v1",
        "order_by": order_by,
        "order_type": order_type,
        "page_size": page_size,
        "normalized_filters": {"get_stock": True},
        "retries_affecting_integrity": retries_affecting_integrity,
        "categories": categories
        or [
            {
                "category_id": 10,
                "category_name": "Hogar",
                "pages_requested": 1,
                "pages_succeeded": 1,
                "pages_failed": 0,
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "EMPTY_PAGE",
                "scope_completeness": "COMPLETE_EMPTY_PAGE",
            }
        ],
    }


# =============================================================================
# 1. REGRESIÓN CRÍTICA SHA-256 HISTÓRICO (v4.2)
# =============================================================================


def test_historical_phase1_sha256_regression_and_idempotency(tmp_path: Path) -> None:
    """Payloads históricos de Fase 1 deben producir EXACTAMENTE el mismo SHA-256 tras Fase 2A."""
    expected_hashes = {
        "phase1a_batch_20261220.json": "b19e38b64e213957a70a0cb11fb6565ff5ab7d01b19ff029f80d9b75e0617fe4",
        "phase1e_capture_e1_20261220.json": "76ac7756f8d77246d742d5ccad99352a58be84225d5bfb81f4619a799e8c28f7",
    }

    client, _ = _make_client(tmp_path, "sha_regression.db")

    for filename, expected_sha in expected_hashes.items():
        path = SNAPSHOTS_DIR / filename
        assert path.exists(), f"Falta snapshot histórico {filename}"
        raw_payload = json.loads(path.read_text(encoding="utf-8"))
        parsed = SnapshotIngestRequest.model_validate(raw_payload)
        computed = compute_payload_sha256(parsed)
        assert computed == expected_sha, f"SHA-256 alterado en {filename}: {computed} != {expected_sha}"

        r1 = client.post("/api/v1/ingest/snapshot", json=raw_payload)
        assert r1.status_code == 200, r1.text
        assert r1.json()["payload_sha256"] == expected_sha
        run1_id = r1.json()["run_id"]

        r2 = client.post("/api/v1/ingest/snapshot", json=raw_payload)
        assert r2.status_code == 200, r2.text
        assert r2.json()["payload_sha256"] == expected_sha
        run2_id = r2.json()["run_id"]

        runs_by_id = {r["run_id"]: r for r in client.get("/api/v1/runs").json()["runs"]}
        assert runs_by_id[run1_id]["is_idempotent_repeat"] is False
        assert runs_by_id[run2_id]["is_idempotent_repeat"] is True


# =============================================================================
# 2. INTEGRIDAD RELACIONAL BIDIRECCIONAL Y EXCLUSIVIDAD VARIABLE EN SQL
# =============================================================================


def test_bidirectional_triggers_and_variable_enforcement_compatible_with_upsert(tmp_path: Path) -> None:
    client, db = _make_client(tmp_path, "triggers.db")

    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "source": "dropi_mcp",
        "products": [
            _simple_product(101, "Simple A", stock=40),
            _variable_product(
                201,
                "Variable A",
                [{"id": 2011, "sku": "V-2011", "stock": 30, "sale_price": "12.00", "suggested_price": "35.00"}],
            ),
            _variable_product(
                202,
                "Variable B",
                [{"id": 2021, "sku": "V-2021", "stock": 30, "sale_price": "12.00", "suggested_price": "35.00"}],
            ),
        ],
        "shipping_quotes": [
            _quote(201, 802, "5.50", variant_id=2011, captured_at_utc=now_iso),
        ],
    }
    res = client.post("/api/v1/ingest/snapshot", json=payload)
    assert res.status_code == 200, res.text

    # Re-ingesta UPSERT legítima de Fase 1 (con variación de stock) debe funcionar sin romperse por triggers
    payload_upsert = {
        "source": "dropi_mcp",
        "products": [
            _simple_product(101, "Simple A Updated", stock=35),
            _variable_product(
                201,
                "Variable A Updated",
                [{"id": 2011, "sku": "V-2011", "stock": 28, "sale_price": "12.00", "suggested_price": "35.00"}],
            ),
        ],
        "shipping_quotes": [],
    }
    res_upsert = client.post("/api/v1/ingest/snapshot", json=payload_upsert)
    assert res_upsert.status_code == 200, res_upsert.text

    # Agregar Variable A con target_variant_id=2011 a watchlist
    w_res = client.post(
        "/api/v1/watchlist/201",
        json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK", "target_variant_id": 2011},
    )
    assert w_res.status_code == 200, w_res.text

    # Intento API de atribuir variant_id a producto SIMPLE -> 409
    bad_simple_quote = {
        "source": "dropi_mcp",
        "products": [],
        "shipping_quotes": [_quote(101, 802, "5.50", variant_id=2011, captured_at_utc=now_iso)],
    }
    r_bad_simple = client.post("/api/v1/ingest/snapshot", json=bad_simple_quote)
    assert r_bad_simple.status_code == 409

    # Intento API de atribuir variante de otro producto (2021 en producto 201) -> 409
    bad_cross_quote = {
        "source": "dropi_mcp",
        "products": [],
        "shipping_quotes": [_quote(201, 732, "6.00", variant_id=2021, captured_at_utc=now_iso)],
    }
    r_bad_cross = client.post("/api/v1/ingest/snapshot", json=bad_cross_quote)
    assert r_bad_cross.status_code == 409

    # Pruebas negativas SQL directas sobre triggers satélite y bidireccionales
    run_id = res.json()["run_id"]
    with db.connection() as conn:
        # 1) Insertar quote para SIMPLE y tratar de atribuir variante (misma product_id en SQL directo) -> SIMPLE_PRODUCT_VARIANT_QUOTE_FORBIDDEN
        conn.execute(
            """
            INSERT INTO product_variants (variant_id, product_id, sku, attributes_json, is_active)
            VALUES (1019, 101, 'V-1019', '[]', 1)
            """
        )
        conn.execute(
            """
            INSERT INTO shipping_quotes (run_id, product_id, city_id, city_name, carrier, service, shipping_cost_usd, cash_on_delivery, captured_at_utc)
            VALUES (?, 101, 802, 'QUITO', 'SERVIENTREGA', 'normal', '5.50', 1, ?)
            """,
            (run_id, now_iso),
        )
        simple_qid = conn.execute("SELECT MAX(quote_id) FROM shipping_quotes WHERE product_id = 101").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="SIMPLE_PRODUCT_VARIANT_QUOTE_FORBIDDEN"):
            conn.execute(
                "INSERT INTO shipping_quote_variants (quote_id, variant_id) VALUES (?, ?)",
                (simple_qid, 1019),
            )

        # 2) Atribución cruzada en SQL directo (quote de 201 con variante 2021)
        var_qid = conn.execute("SELECT quote_id FROM shipping_quotes WHERE product_id = 201 LIMIT 1").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="CROSS_PRODUCT_VARIANT_ATTRIBUTION_FORBIDDEN"):
            conn.execute(
                "UPDATE shipping_quote_variants SET variant_id = 2021 WHERE quote_id = ?",
                (var_qid,),
            )

        # 3) Trigger bidireccional: intentar degradar products.product_type de VARIABLE a SIMPLE
        with pytest.raises(sqlite3.IntegrityError, match="CANNOT_CHANGE_PRODUCT_TYPE_WITH_PINNED_WATCHLIST_VARIANT"):
            conn.execute("UPDATE products SET product_type = 'SIMPLE' WHERE product_id = 201")

        # 4) Trigger bidireccional: intentar cambiar product_id de product_variants referenciada
        with pytest.raises(sqlite3.IntegrityError, match="CANNOT_REASSIGN_VARIANT_PINNED_IN_WATCHLIST"):
            conn.execute("UPDATE product_variants SET product_id = 202 WHERE variant_id = 2011")

        # 5) Trigger bidireccional: intentar cambiar product_id de shipping_quotes referenciada
        with pytest.raises(sqlite3.IntegrityError, match="CANNOT_CHANGE_QUOTE_PRODUCT_ID_WITH_VARIANT_ATTRIBUTION"):
            conn.execute("UPDATE shipping_quotes SET product_id = 202 WHERE quote_id = ?", (var_qid,))

        # 6) ON DELETE RESTRICT en watchlist_items impide borrar producto 201
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM products WHERE product_id = 201")


# =============================================================================
# 3. WATCHLIST ZERO-PII, IDEMPOTENCIA Y DESAMBIGUACIÓN DE LOS 5 ESTADOS DE VARIANTES
# =============================================================================


def test_watchlist_zero_pii_and_idempotency(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, "wl_zero_pii.db")
    client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(301, "Prod ZeroPII", stock=40)], "shipping_quotes": []},
    )

    # notes rechazado con 422 (extra="forbid")
    r_notes = client.post(
        "/api/v1/watchlist/301",
        json={"priority": "HIGH", "watch_reason": "MANUAL_REVIEW", "notes": "Llamar al 0999999999"},
    )
    assert r_notes.status_code == 422

    # POST idempotente
    r1 = client.post("/api/v1/watchlist/301", json={"priority": "LOW", "watch_reason": "MANUAL_REVIEW"})
    assert r1.status_code == 200
    assert "notes" not in r1.json()
    assert r1.json()["priority"] == "LOW"

    r2 = client.post("/api/v1/watchlist/301", json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK"})
    assert r2.status_code == 200
    assert r2.json()["priority"] == "HIGH"
    assert r2.json()["watch_reason"] == "MONITOR_STOCK"

    # DELETE idempotente
    d1 = client.delete("/api/v1/watchlist/301")
    assert d1.status_code == 200
    assert d1.json()["status"] == "DELETED"
    d2 = client.delete("/api/v1/watchlist/301")
    assert d2.status_code == 200
    assert d2.json()["status"] == "ALREADY_ABSENT"


def test_watchlist_variant_states_disambiguation_and_no_silent_substitution(tmp_path: Path) -> None:
    client, db = _make_client(tmp_path, "wl_states.db")

    # Ingesta 1:
    # - 401: VARIABLE con 2 variantes activas, ambas stock=0 -> FULL_PRODUCT_OOS (NO NO_ACTIVE_VARIANT_FOR_VARIABLE)
    # - 402: VARIABLE con 2 variantes: 4021 (stock=0) y 4022 (stock=40) -> USER_PINNED en 4021 => TARGET_VARIANT_OOS
    # - 403: VARIABLE con 2 variantes: 4031 (stock=30) y 4032 (stock=30) -> en ingesta 2 desaparecerá 4031 => PINNED_VARIANT_UNOBSERVED
    # - 404: VARIABLE sin ninguna variante activa (lo marcaremos is_active=0) => NO_ACTIVE_VARIANT_FOR_VARIABLE
    # - 405: SIMPLE sin snapshot de stock => UNKNOWN_STOCK
    r1 = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                _variable_product(
                    401,
                    "Var All OOS",
                    [
                        {"id": 4011, "sku": "V4011", "stock": 0, "sale_price": "10.00", "suggested_price": "30.00"},
                        {"id": 4012, "sku": "V4012", "stock": 0, "sale_price": "10.00", "suggested_price": "30.00"},
                    ],
                ),
                _variable_product(
                    402,
                    "Var Target OOS",
                    [
                        {"id": 4021, "sku": "V4021", "stock": 0, "sale_price": "10.00", "suggested_price": "30.00"},
                        {"id": 4022, "sku": "V4022", "stock": 40, "sale_price": "10.00", "suggested_price": "30.00"},
                    ],
                ),
                _variable_product(
                    403,
                    "Var Pinned Disappears",
                    [
                        {"id": 4031, "sku": "V4031", "stock": 30, "sale_price": "10.00", "suggested_price": "30.00"},
                        {"id": 4032, "sku": "V4032", "stock": 30, "sale_price": "10.00", "suggested_price": "30.00"},
                    ],
                ),
                _variable_product(
                    404,
                    "Var No Active Variants",
                    [{"id": 4041, "sku": "V4041", "stock": 25, "sale_price": "10.00", "suggested_price": "30.00"}],
                ),
                _simple_product(405, "Simple Unknown Stock", stock=25),
            ],
            "shipping_quotes": [],
        },
    )
    assert r1.status_code == 200

    # Fijar 4031 en 403 antes de la segunda captura donde 4031 deja de observarse
    assert client.post("/api/v1/watchlist/401", json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK"}).status_code == 200
    assert (
        client.post(
            "/api/v1/watchlist/402",
            json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK", "target_variant_id": 4021},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/watchlist/403",
            json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK", "target_variant_id": 4031},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/watchlist/404", json={"priority": "MEDIUM", "watch_reason": "MANUAL_REVIEW"}).status_code == 200
    assert client.post("/api/v1/watchlist/405", json={"priority": "LOW", "watch_reason": "MANUAL_REVIEW"}).status_code == 200

    # Ingesta 2: 403 solo devuelve variante 4032 (4031 no observada en último snapshot)
    r2 = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                _variable_product(
                    403,
                    "Var Pinned Disappears",
                    [{"id": 4032, "sku": "V4032", "stock": 35, "sale_price": "10.00", "suggested_price": "30.00"}],
                )
            ],
            "shipping_quotes": [],
        },
    )
    assert r2.status_code == 200

    # Simular en DB aislada de prueba: 404 sin variantes activas, y 405 sin snapshot de stock
    with db.transaction() as conn:
        conn.execute("UPDATE product_variants SET is_active = 0 WHERE product_id = 404")
        conn.execute("DELETE FROM stock_snapshots WHERE product_id = 405")

    wl = client.get("/api/v1/watchlist").json()
    by_pid = {it["product_id"]: it for it in wl["items"]}

    # 401 -> FULL_PRODUCT_OOS
    assert by_pid[401]["availability_status"] == "FULL_PRODUCT_OOS"
    assert by_pid[401]["quote_planning_blocked"] is True
    assert by_pid[401]["quote_planning_block_reason"] == "FULL_PRODUCT_OOS"
    assert by_pid[401]["needs_shipping_quote"] is False

    # 402 -> TARGET_VARIANT_OOS (NO sustituye 4021 por 4022)
    assert by_pid[402]["evaluated_variant_id"] == 4021
    assert by_pid[402]["variant_selection_mode"] == "USER_PINNED"
    assert by_pid[402]["observed_product_stock_qty"] == 40
    assert by_pid[402]["observed_target_variant_stock_qty"] == 0
    assert by_pid[402]["availability_status"] == "TARGET_VARIANT_OOS"
    assert by_pid[402]["quote_planning_blocked"] is True
    assert by_pid[402]["quote_planning_block_reason"] == "TARGET_VARIANT_OOS"
    assert by_pid[402]["needs_shipping_quote"] is False

    # 403 -> PINNED_VARIANT_UNOBSERVED (NO sustituye 4031 por 4032)
    assert by_pid[403]["evaluated_variant_id"] == 4031
    assert by_pid[403]["variant_selection_mode"] == "USER_PINNED"
    assert by_pid[403]["observed_product_stock_qty"] == 35
    assert by_pid[403]["observed_target_variant_stock_qty"] is None
    assert by_pid[403]["availability_status"] == "PINNED_VARIANT_UNOBSERVED"
    assert by_pid[403]["quito_802"] == "PINNED_VARIANT_UNOBSERVED"
    assert by_pid[403]["guayaquil_732"] == "PINNED_VARIANT_UNOBSERVED"
    assert by_pid[403]["quote_planning_blocked"] is True
    assert by_pid[403]["quote_planning_block_reason"] == "PINNED_VARIANT_UNOBSERVED"
    assert by_pid[403]["needs_shipping_quote"] is False

    # 404 -> NO_ACTIVE_VARIANT_FOR_VARIABLE
    assert by_pid[404]["availability_status"] == "NO_ACTIVE_VARIANT_FOR_VARIABLE"
    assert by_pid[404]["quote_planning_blocked"] is True
    assert by_pid[404]["quote_planning_block_reason"] == "NO_ACTIVE_VARIANT_FOR_VARIABLE"
    assert by_pid[404]["needs_shipping_quote"] is False

    # 405 -> UNKNOWN_STOCK
    assert by_pid[405]["availability_status"] == "UNKNOWN_STOCK"
    assert by_pid[405]["quote_planning_blocked"] is True
    assert by_pid[405]["quote_planning_block_reason"] == "UNKNOWN_STOCK"
    assert by_pid[405]["needs_shipping_quote"] is False

    # quote-plan excluye los 5 con sus motivos exactos
    plan = client.get("/api/v1/watchlist/quote-plan?max_calls_per_batch=4").json()
    assert plan["execution_mode"] == "DECLARATIVE_PLAN_ONLY"
    assert plan["total_pending_calls"] == 0
    excl = {e["product_id"]: e["exclusion_reason"] for e in plan["excluded_watchlist_products"]}
    assert excl == {
        401: "FULL_PRODUCT_OOS",
        402: "TARGET_VARIANT_OOS",
        403: "PINNED_VARIANT_UNOBSERVED",
        404: "NO_ACTIVE_VARIANT_FOR_VARIABLE",
        405: "UNKNOWN_STOCK",
    }


# =============================================================================
# 4. TTL (168h), CLOCK SKEW (300s), COBERTURA INDEPENDIENTE Y QUOTE-PLAN
# =============================================================================


def test_ttl_clock_skew_partial_destinations_and_quote_plan_anti_fragmentation(tmp_path: Path) -> None:
    client, db = _make_client(tmp_path, "ttl_and_plan.db")
    now = datetime.now(timezone.utc)
    fresh_ts = (now - timedelta(hours=2)).isoformat()
    expired_ts = (now - timedelta(hours=200)).isoformat()
    future_ts = (now + timedelta(seconds=600)).isoformat()  # > 300s skew

    # Timestamp sin zona horaria debe rechazarse con 422 en ingest
    r_naive = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [_simple_product(500, "Naive TS", stock=30)],
            "shipping_quotes": [_quote(500, 802, "5.50", captured_at_utc="2026-12-20T10:00:00")],
        },
    )
    assert r_naive.status_code == 422

    # Ingesta válida:
    # - 501 SIMPLE: UIO OBSERVED (fresh), GYE EXPIRED -> falta solo GYE (1 llamada)
    # - 502 SIMPLE: UIO FUTURE_TIMESTAMP, GYE UNKNOWN -> faltan ambos (2 llamadas)
    # - 503 SIMPLE: sin cotizaciones (y coste 0 ignorado) -> faltan ambos (2 llamadas)
    # - 504 VARIABLE: cotización legacy sin variant_id -> VARIANT_UNATTRIBUTED (2 llamadas)
    # - 505 SIMPLE: ambas fresh -> ALREADY_QUOTED_BOTH_DESTINATIONS
    r_ok = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                _simple_product(501, "Prod 501", stock=30),
                _simple_product(502, "Prod 502", stock=30),
                _simple_product(503, "Prod 503", stock=30),
                _variable_product(
                    504,
                    "Prod 504 Var",
                    [{"id": 5041, "sku": "V5041", "stock": 30, "sale_price": "12.00", "suggested_price": "35.00"}],
                ),
                _simple_product(505, "Prod 505 Quoted", stock=30),
            ],
            "shipping_quotes": [
                _quote(501, 802, "5.50", captured_at_utc=fresh_ts),
                _quote(501, 732, "6.00", captured_at_utc=expired_ts),
                _quote(502, 802, "5.50", captured_at_utc=future_ts),
                _quote(503, 802, "0.00", captured_at_utc=fresh_ts),  # coste 0 ignorado
                _quote(504, 802, "5.50", captured_at_utc=fresh_ts),  # legacy sin variant_id
                _quote(505, 802, "5.50"),  # omite captured_at_utc -> servidor genera UTC válido
                _quote(505, 732, "6.00"),
            ],
        },
    )
    assert r_ok.status_code == 200, r_ok.text

    for pid in (501, 502, 503, 504, 505):
        assert client.post(f"/api/v1/watchlist/{pid}", json={"priority": "HIGH", "watch_reason": "MONITOR_STOCK"}).status_code == 200

    wl = {it["product_id"]: it for it in client.get("/api/v1/watchlist").json()["items"]}
    assert wl[501]["quito_802"] == "OBSERVED"
    assert wl[501]["guayaquil_732"] == "EXPIRED"
    assert wl[501]["needs_shipping_quote"] is True

    assert wl[502]["quito_802"] == "FUTURE_TIMESTAMP"
    assert wl[502]["guayaquil_732"] == "UNKNOWN"

    assert wl[504]["quito_802"] == "VARIANT_UNATTRIBUTED"
    assert wl[504]["guayaquil_732"] == "UNKNOWN"

    assert wl[505]["quito_802"] == "OBSERVED"
    assert wl[505]["guayaquil_732"] == "OBSERVED"
    assert wl[505]["needs_shipping_quote"] is False

    # Validación de límites max_calls_per_batch (2..4)
    assert client.get("/api/v1/watchlist/quote-plan?max_calls_per_batch=1").status_code == 422
    assert client.get("/api/v1/watchlist/quote-plan?max_calls_per_batch=5").status_code == 422

    # Anti-fragmentación con max_calls_per_batch=2:
    # 501 usa 1 llamada en lote 1; 502 necesita 2 llamadas -> NO se parte entre lote 1 y 2, salta completo a lote 2!
    plan = client.get("/api/v1/watchlist/quote-plan?max_calls_per_batch=2").json()
    assert plan["execution_mode"] == "DECLARATIVE_PLAN_ONLY"
    items_by_pid: dict[int, list[dict]] = {}
    for it in plan["items"]:
        items_by_pid.setdefault(it["product_id"], []).append(it)

    assert len(items_by_pid[501]) == 1
    assert items_by_pid[501][0]["destination_city_id"] == 732
    assert items_by_pid[501][0]["inclusion_reason"] == "EXPIRED_QUOTE"
    assert items_by_pid[501][0]["suggested_batch_number"] == 1

    # 502, 503 y 504 tienen ambos destinos en el MISMO lote cada uno
    for pid in (502, 503, 504):
        batches = {x["suggested_batch_number"] for x in items_by_pid[pid]}
        assert len(batches) == 1, f"Producto {pid} fue fragmentado entre lotes: {batches}"

    # 505 excluido por ALREADY_QUOTED_BOTH_DESTINATIONS
    excl = {e["product_id"]: e["exclusion_reason"] for e in plan["excluded_watchlist_products"]}
    assert excl[505] == "ALREADY_QUOTED_BOTH_DESTINATIONS"


# =============================================================================
# 5. COMPARADOR LONGITUDINAL Y METADATOS DECLARADOS
# =============================================================================


def test_compare_endpoint_comparability_validation_and_declared_metadata(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, "compare.db")

    # Metadatos contradictorios rechazados con 422
    bad_meta = _capture_metadata(
        categories=[
            {
                "category_id": 10,
                "category_name": "Hogar",
                "pages_requested": 2,
                "pages_succeeded": 1,
                "pages_failed": 0,  # suma != 2
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "EMPTY_PAGE",
                "scope_completeness": "COMPLETE_EMPTY_PAGE",
            }
        ]
    )
    r_bad_meta = client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(601, "P601")], "shipping_quotes": [], "capture_metadata": bad_meta},
    )
    assert r_bad_meta.status_code == 422

    # Categorías duplicadas -> 422
    dup_cat_meta = _capture_metadata(
        categories=[
            {
                "category_id": 10,
                "category_name": "Hogar",
                "pages_requested": 1,
                "pages_succeeded": 1,
                "pages_failed": 0,
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "EMPTY_PAGE",
                "scope_completeness": "COMPLETE_EMPTY_PAGE",
            },
            {
                "category_id": 10,
                "category_name": "Hogar Dup",
                "pages_requested": 1,
                "pages_succeeded": 1,
                "pages_failed": 0,
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "EMPTY_PAGE",
                "scope_completeness": "COMPLETE_EMPTY_PAGE",
            },
        ]
    )
    r_dup = client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(601, "P601")], "shipping_quotes": [], "capture_metadata": dup_cat_meta},
    )
    assert r_dup.status_code == 422

    # Corridas completas comparables (run A y run B)
    run_a = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [_simple_product(601, "P601", stock=50)],
            "shipping_quotes": [],
            "capture_metadata": _capture_metadata(),
        },
    ).json()["run_id"]

    run_b = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [_simple_product(601, "P601", stock=42)],
            "shipping_quotes": [],
            "capture_metadata": _capture_metadata(),
        },
    ).json()["run_id"]

    # HTTP 422 si baseline == target; HTTP 404 si alguno no existe
    assert client.get(f"/api/v1/compare?baseline_run_id={run_a}&target_run_id={run_a}").status_code == 422
    assert client.get(f"/api/v1/compare?baseline_run_id={run_a}&target_run_id=non-existent").status_code == 404

    # Estado COMPARABLE mantiene metadata_origin="DECLARED" y external_completeness_certified=False
    cmp_ok = client.get(f"/api/v1/compare?baseline_run_id={run_a}&target_run_id={run_b}")
    assert cmp_ok.status_code == 200, cmp_ok.text
    body = cmp_ok.json()
    assert body["comparability"]["status"] == "COMPARABLE"
    assert body["interpretation_allowed"] is True
    assert body["comparability"]["metadata_origin"] == "DECLARED"
    assert body["comparability"]["external_completeness_certified"] is False
    assert body["counts_by_change_type"]["STOCK_DECREASE"] == 1
    assert "PARTIAL_VARIANT_OOS" in body["counts_by_product_availability_state"]
    assert "FULL_PRODUCT_OOS" in body["counts_by_product_availability_state"]

    # Corridas parciales con igual alcance vs distinto alcance
    partial_meta_2p = _capture_metadata(
        categories=[
            {
                "category_id": 10,
                "category_name": "Hogar",
                "pages_requested": 2,
                "pages_succeeded": 2,
                "pages_failed": 0,
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "MAX_PAGES_CAP",
                "scope_completeness": "PARTIAL_CAP",
            }
        ]
    )
    partial_meta_1p = _capture_metadata(
        categories=[
            {
                "category_id": 10,
                "category_name": "Hogar",
                "pages_requested": 1,
                "pages_succeeded": 1,
                "pages_failed": 0,
                "items_received": 1,
                "errors_count": 0,
                "retries_count": 0,
                "stop_reason": "MAX_PAGES_CAP",
                "scope_completeness": "PARTIAL_CAP",
            }
        ]
    )
    run_p2 = client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(602, "P602", stock=20)], "shipping_quotes": [], "capture_metadata": partial_meta_2p},
    ).json()["run_id"]
    run_p1 = client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(602, "P602", stock=18)], "shipping_quotes": [], "capture_metadata": partial_meta_1p},
    ).json()["run_id"]

    # Distinto número de páginas parciales -> INCOMPATIBLE_OR_UNKNOWN y interpretation_allowed=False
    cmp_incomp = client.get(f"/api/v1/compare?baseline_run_id={run_p2}&target_run_id={run_p1}").json()
    assert cmp_incomp["comparability"]["status"] == "INCOMPATIBLE_OR_UNKNOWN"
    assert cmp_incomp["interpretation_allowed"] is False
    assert cmp_incomp["comparability"]["metadata_origin"] == "DECLARED"
    assert cmp_incomp["comparability"]["external_completeness_certified"] is False

    # Corrida sin capture_metadata (legacy) -> INCOMPATIBLE_OR_UNKNOWN
    run_legacy = client.post(
        "/api/v1/ingest/snapshot",
        json={"source": "dropi_mcp", "products": [_simple_product(603, "P603", stock=15)], "shipping_quotes": []},
    ).json()["run_id"]
    cmp_legacy = client.get(f"/api/v1/compare?baseline_run_id={run_legacy}&target_run_id={run_a}").json()
    assert cmp_legacy["comparability"]["status"] == "INCOMPATIBLE_OR_UNKNOWN"
    assert cmp_legacy["interpretation_allowed"] is False


# =============================================================================
# 6. AISLAMIENTO MCP / CERO CDN / CERO INNERHTML / OPENAPI SOLO LECTURA COMERCIAL
# =============================================================================


def test_phase2a_static_mcp_isolation_and_ui_hygiene(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, "hygiene.db")

    # OpenAPI no expone endpoints MCP ni escritura comercial de órdenes
    openapi = client.get("/openapi.json").json()
    paths = list(openapi["paths"].keys())
    for p in paths:
        assert "create_order" not in p.lower()
        assert "fingerprint" not in p.lower()
        assert "/mcp" not in p.lower()

    # Cero imports de clientes HTTP externos o subprocess en app/
    app_dir = PROJECT_ROOT / "app"
    forbidden_imports = ("import httpx", "from httpx", "import requests", "from requests", "import subprocess", "from subprocess")
    for py_file in app_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for bad in forbidden_imports:
            assert bad not in content, f"Import prohibido '{bad}' encontrado en {py_file}"

    # UI estática: cero innerHTML y cero CDN externos
    static_dir = PROJECT_ROOT / "app" / "static"
    for asset in ("index.html", "app.js", "styles.css"):
        text = (static_dir / asset).read_text(encoding="utf-8")
        assert "innerHTML" not in text, f"innerHTML detectado en {asset}"
        assert "http://" not in text and "https://" not in text, f"URL externa detectada en {asset}"
