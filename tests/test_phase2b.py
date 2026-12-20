from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import Database
from app.main import create_app
from app.schemas.phase2b import format_canonical_utc
from app.services.external_evidence_service import ExternalEvidenceService

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$")


def _setup_client(tmp_path: Path, name: str = "phase2b.db") -> tuple[TestClient, Database, dict[str, str]]:
    app = create_app(db_path=tmp_path / name)
    client = TestClient(app)
    csrf = client.get("/api/v1/session/csrf").json()["csrf_token"]
    headers = {"X-Dropi-CSRF": csrf}
    return client, app.state.db, headers


def _seed_product(client: TestClient, pid: int, name: str = "Prod Test", *, quote: bool = True) -> None:
    quotes = []
    if quote:
        quotes = [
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
        ]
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
                    "stock": 100,
                    "sale_price": "10.00",
                    "suggested_price": "38.00",
                    "active": True,
                    "user_id": 1001,
                    "variations": [],
                }
            ],
            "shipping_quotes": quotes,
        },
    )
    assert r.status_code == 200, r.text


# =============================================================================
# 1. ESQUEMA (12 TABLAS / 11 TRIGGERS), ON DELETE RESTRICT Y COMPATIBILIDAD UPSERT
# =============================================================================


def test_phase2b_schema_12_tables_11_triggers_restrict_and_upsert(tmp_path: Path) -> None:
    client, db, headers = _setup_client(tmp_path, "schema.db")
    _seed_product(client, 195200, "REGLA DIGITAL")

    with db.connection() as conn:
        rows = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
    tables = {r[1] for r in rows if r[0] == "table" and not r[1].startswith("sqlite_")}
    triggers = {r[1] for r in rows if r[0] == "trigger"}
    assert len(tables) == 12
    assert "external_market_evidence" in tables
    assert len(triggers) == 11
    assert {
        "trg_eme_validate_insert",
        "trg_eme_protect_immutability_and_transitions",
        "trg_eme_forbid_delete",
        "trg_products_protect_eme_update",
    }.issubset(triggers)

    now_utc = format_canonical_utc(datetime.now(timezone.utc) - timedelta(minutes=2))
    r_ev = client.post(
        "/api/v1/products/195200/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-123456-regla",
            "observed_at_utc": now_utc,
            "verification_status": "VERIFIED_HITL",
            "product_match_confidence": "MATCH_EXACT",
            "observed_price_amount": "35.00",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
    )
    assert r_ev.status_code == 200, r_ev.text
    ev_body = r_ev.json()
    assert CANONICAL_UTC_RE.match(ev_body["observed_at_utc"])
    assert CANONICAL_UTC_RE.match(ev_body["expires_at_utc"])
    assert CANONICAL_UTC_RE.match(ev_body["created_at_utc"])

    # UPSERT legítimo de Fase 1 sigue funcionando sin romperse por trg_products_protect_eme_update
    _seed_product(client, 195200, "REGLA DIGITAL UPDATED", quote=False)

    # ON DELETE RESTRICT impide borrar producto con evidencia externa
    with db.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM products WHERE product_id = 195200")
        with pytest.raises(sqlite3.IntegrityError, match="CANNOT_CHANGE_PRODUCT_ID_WITH_EXTERNAL_EVIDENCE"):
            conn.execute("UPDATE products SET product_id = 999999 WHERE product_id = 195200")


# =============================================================================
# 2. ZERO-PII, URLS OFFLINE (http:// y user:pass@ -> 422 SIN PERSISTENCIA) Y CHECK SQL
# =============================================================================


def test_reject_notes_http_and_credential_urls_422_zero_persist_and_sql_glob(tmp_path: Path) -> None:
    client, db, headers = _setup_client(tmp_path, "urls_and_sql.db")
    _seed_product(client, 3770, "COLLARES")
    now_utc = format_canonical_utc(datetime.now(timezone.utc) - timedelta(minutes=1))

    base = {
        "source_type": "MERCADOLIBRE_EC_HITL",
        "observation_type": "PUBLISHED_PRICE",
        "source_url": "https://articulo.mercadolibre.com.ec/MEC-100",
        "observed_at_utc": now_utc,
        "verification_status": "VERIFIED_HITL",
        "product_match_confidence": "MATCH_EXACT",
        "observed_price_amount": "40.00",
        "observed_currency": "USD",
        "price_presentation_comparability": "COMPARABLE_EXACT",
    }

    # notes / extra fields / ttl_hours / OTHER_PUBLIC_SOURCE_HITL -> 422
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "notes": "texto libre"}).status_code == 422
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "ttl_hours": 999}).status_code == 422
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "source_type": "OTHER_PUBLIC_SOURCE_HITL"}).status_code == 422

    # http:// y user:pass@ -> HTTP 422 y 0 filas persistidas
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "source_url": "http://articulo.mercadolibre.com.ec/MEC-100"}).status_code == 422
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "source_url": "https://user:pass@articulo.mercadolibre.com.ec/MEC-100"}).status_code == 422
    assert client.post("/api/v1/products/3770/external-evidence", headers=headers, json={**base, "source_url": "https://evil.example.com/MEC-100"}).status_code == 422

    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM external_market_evidence").fetchone()[0] == 0

        # Pruebas directas SQLite CHECK: '12.50abc' bloqueado por GLOB; hex inválido bloqueado; oldest_ad > observed_at bloqueado
        exp_utc = format_canonical_utc(datetime.now(timezone.utc) + timedelta(hours=168))
        good_hex = "a" * 64
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO external_market_evidence (
                    product_id, source_type, observation_type, source_url, canonical_url_sha256,
                    observed_at_utc, expires_at_utc, verification_status, evidence_status, product_match_confidence,
                    observed_price_amount, observed_currency, price_presentation_comparability, created_at_utc
                ) VALUES (3770, 'MERCADOLIBRE_EC_HITL', 'PUBLISHED_PRICE', 'https://mercadolibre.com.ec/x', ?, ?, ?, 'VERIFIED_HITL', 'OBSERVED', 'MATCH_EXACT', '12.50abc', 'USD', 'COMPARABLE_EXACT', ?)
                """,
                (good_hex, now_utc, exp_utc, now_utc),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO external_market_evidence (
                    product_id, source_type, observation_type, source_url, canonical_url_sha256,
                    observed_at_utc, expires_at_utc, verification_status, evidence_status, product_match_confidence,
                    observed_price_amount, observed_currency, price_presentation_comparability, created_at_utc
                ) VALUES (3770, 'MERCADOLIBRE_EC_HITL', 'PUBLISHED_PRICE', 'https://mercadolibre.com.ec/x', ?, ?, ?, 'VERIFIED_HITL', 'OBSERVED', 'MATCH_EXACT', '12.50', 'USD', 'COMPARABLE_EXACT', ?)
                """,
                ("Z" * 64, now_utc, exp_utc, now_utc),
            )
        future_ad = format_canonical_utc(datetime.now(timezone.utc) + timedelta(hours=5))
        with pytest.raises(sqlite3.IntegrityError, match="OLDEST_AD_DATE_CANNOT_EXCEED_OBSERVED_AT"):
            conn.execute(
                """
                INSERT INTO external_market_evidence (
                    product_id, source_type, observation_type, source_url, canonical_url_sha256,
                    observed_at_utc, expires_at_utc, verification_status, evidence_status, product_match_confidence,
                    active_ads_count, oldest_ad_start_date_utc, created_at_utc
                ) VALUES (3770, 'META_ADS_LIBRARY_HITL', 'AD_ACTIVITY', 'https://facebook.com/ads/library/?id=1', ?, ?, ?, 'VERIFIED_HITL', 'OBSERVED', 'MATCH_EXACT', 3, ?, ?)
                """,
                (good_hex, now_utc, exp_utc, future_ad, now_utc),
            )


# =============================================================================
# 3. OBSERVACIONES CERO / NONE (4 CASOS DISTINTOS) Y SEPARACIÓN DE RESEÑAS
# =============================================================================


def test_zero_and_none_observations_four_cases_and_reviews_separation(tmp_path: Path) -> None:
    client, db, headers = _setup_client(tmp_path, "zero_none.db")
    for pid in (101, 102, 103, 104, 105):
        _seed_product(client, pid, f"Prod {pid}")

    now = datetime.now(timezone.utc)
    obs_recent = format_canonical_utc(now - timedelta(hours=1))
    obs_old = format_canonical_utc(now - timedelta(hours=200))  # > 168h -> EXPIRED

    # Caso 1 (pid=101): Ausencia total de evidencia -> INSUFFICIENT_EVIDENCE
    a1 = client.get("/api/v1/products/101/external-evidence").json()["assessment"]
    assert a1["market_validation_status"] == "INSUFFICIENT_EVIDENCE"
    assert a1["external_demand_status"] == "NO_EVIDENCE"
    assert a1["demand_evidence_quality"] == "NONE"

    # Caso 2 (pid=102): Evidencias válidas con valor 0 / NONE -> se conservan, trazables, NO activan AD_ACTIVITY_ONLY ni PUBLIC_SIGNAL_OBSERVED
    r_z1 = client.post(
        "/api/v1/products/102/external-evidence",
        headers=headers,
        json={
            "source_type": "META_ADS_LIBRARY_HITL",
            "observation_type": "AD_ACTIVITY",
            "source_url": "https://www.facebook.com/ads/library/?id=zero1",
            "observed_at_utc": obs_recent,
            "active_ads_count": 0,
        },
    )
    r_z2 = client.post(
        "/api/v1/products/102/external-evidence",
        headers=headers,
        json={
            "source_type": "GOOGLE_SEARCH_TRENDS_HITL",
            "observation_type": "SEARCH_INTEREST_OBSERVATION",
            "source_url": "https://trends.google.com/trends/explore?geo=EC&q=prod102",
            "observed_at_utc": obs_recent,
            "search_interest_index": 0,
            "trends_region": "EC",
            "trends_time_window": "LAST_30_DAYS",
            "trends_search_type": "WEB_SEARCH",
            "trends_term_match_type": "EXACT_PRODUCT_NAME",
            "trends_normalization_context": "SINGLE_TERM_STANDALONE",
        },
    )
    r_z3 = client.post(
        "/api/v1/products/102/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLIC_TRANSACTION_SIGNAL",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-102",
            "observed_at_utc": obs_recent,
            "public_sales_signal_tier": "NONE",
        },
    )
    assert r_z1.status_code == 200 and r_z2.status_code == 200 and r_z3.status_code == 200
    a2 = client.get("/api/v1/products/102/external-evidence").json()["assessment"]
    assert a2["market_validation_status"] == "EXTERNAL_EVIDENCE_OBSERVED"
    assert a2["external_demand_status"] == "NO_EVIDENCE"
    assert a2["demand_evidence_quality"] == "NONE"
    assert len(a2["evidence_traceability"]["active_evidence_ids"]) == 3
    assert set(a2["evidence_traceability"]["demand_evidence_ids"]) == {
        r_z1.json()["evidence_id"],
        r_z2.json()["evidence_id"],
        r_z3.json()["evidence_id"],
    }

    # Caso 3 (pid=103): Evidencia positiva de ventas públicas -> PUBLIC_TRANSACTION_SIGNAL_OBSERVED + SINGLE_SOURCE_VERIFIED
    r_pos = client.post(
        "/api/v1/products/103/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLIC_TRANSACTION_SIGNAL",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-103",
            "observed_at_utc": obs_recent,
            "public_sales_signal_tier": "MEDIUM_11_TO_50",
        },
    )
    assert r_pos.status_code == 200
    a3 = client.get("/api/v1/products/103/external-evidence").json()["assessment"]
    assert a3["market_validation_status"] == "PUBLIC_TRANSACTION_SIGNAL_OBSERVED"
    assert a3["external_demand_status"] == "PUBLIC_SIGNAL_OBSERVED"
    assert a3["demand_evidence_quality"] == "SINGLE_SOURCE_VERIFIED"

    # Caso 4 (pid=104): Evidencia expirada -> EXPIRED_EVIDENCE / EXPIRED_ONLY (sin borrar registro)
    r_exp = client.post(
        "/api/v1/products/104/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLIC_TRANSACTION_SIGNAL",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-104",
            "observed_at_utc": obs_old,
            "public_sales_signal_tier": "HIGH_OVER_50",
        },
    )
    assert r_exp.status_code == 200
    assert r_exp.json()["effective_evidence_status"] == "EXPIRED"
    a4 = client.get("/api/v1/products/104/external-evidence").json()["assessment"]
    assert a4["market_validation_status"] == "EXPIRED_EVIDENCE"
    assert a4["external_demand_status"] == "EXPIRED_ONLY"
    assert a4["expired_evidence_count"] == 1

    # Caso 5 (pid=105): Solo verified_reviews_count > 0 NUNCA dispara PUBLIC_SIGNAL_OBSERVED ni PUBLIC_TRANSACTION_SIGNAL_OBSERVED
    r_rev = client.post(
        "/api/v1/products/105/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLIC_TRANSACTION_SIGNAL",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-105",
            "observed_at_utc": obs_recent,
            "verified_reviews_count": 42,
        },
    )
    assert r_rev.status_code == 200
    a5 = client.get("/api/v1/products/105/external-evidence").json()["assessment"]
    assert a5["market_validation_status"] == "EXTERNAL_EVIDENCE_OBSERVED"
    assert a5["external_demand_status"] == "NO_EVIDENCE"
    assert a5["demand_evidence_quality"] == "NONE"
    assert a5["verified_reviews_summary"]["has_verified_reviews"] is True
    assert a5["verified_reviews_summary"]["max_verified_reviews_count"] == 42


# =============================================================================
# 4. CADENA DE SUPERSESIÓN E1 -> E2 -> E3, INMUTABILIDAD, DAG Y NO REACTIVACIÓN
# =============================================================================


def test_superseding_chain_e1_e2_e3_immutability_and_no_reactivation(tmp_path: Path) -> None:
    client, db, headers = _setup_client(tmp_path, "supersede.db")
    _seed_product(client, 215894, "EXCAVADORA")
    now = datetime.now(timezone.utc)
    url = "https://articulo.mercadolibre.com.ec/MEC-215894"

    e1 = client.post(
        "/api/v1/products/215894/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": url,
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=3)),
            "observed_price_amount": "45.00",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
    ).json()

    # Evidencia UNVERIFIED / moneda UNKNOWN NO puede sustituir a E1
    bad_unver = client.post(
        "/api/v1/products/215894/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": url,
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=2, minutes=30)),
            "observed_price_amount": "99.00",
            "observed_currency": "UNKNOWN",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
    ).json()
    assert bad_unver["effective_evidence_status"] == "UNVERIFIED"

    # E2 sustituye a E1
    e2 = client.post(
        "/api/v1/products/215894/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": url,
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=2)),
            "observed_price_amount": "48.00",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
    ).json()

    # E3 sustituye a E2 (NO altera E1 -> E2)
    e3 = client.post(
        "/api/v1/products/215894/external-evidence",
        headers=headers,
        json={
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": url,
            "observed_at_utc": format_canonical_utc(now - timedelta(hours=1)),
            "observed_price_amount": "49.99",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
    ).json()

    hist = {
        r["evidence_id"]: r
        for r in client.get("/api/v1/products/215894/external-evidence").json()["history"]
    }
    assert hist[e1["evidence_id"]]["effective_evidence_status"] == "SUPERSEDED"
    assert hist[e1["evidence_id"]]["superseded_by_evidence_id"] == e2["evidence_id"]
    assert hist[e1["evidence_id"]]["observed_price_amount"] == "45.00"

    assert hist[e2["evidence_id"]]["effective_evidence_status"] == "SUPERSEDED"
    assert hist[e2["evidence_id"]]["superseded_by_evidence_id"] == e3["evidence_id"]
    assert hist[e3["evidence_id"]]["effective_evidence_status"] == "OBSERVED"
    assert hist[e3["evidence_id"]]["superseded_by_evidence_id"] is None

    # Solo E3 participa en ACTIVE_SET
    assess = client.get("/api/v1/products/215894/external-evidence").json()["assessment"]
    assert assess["evidence_traceability"]["active_evidence_ids"] == [e3["evidence_id"]]

    # PATCH sobre terminal (SUPERSEDED) -> HTTP 409
    r_patch_sup = client.patch(
        f"/api/v1/external-evidence/{e1['evidence_id']}/status",
        headers=headers,
        json={"evidence_status": "INVALID_SOURCE"},
    )
    assert r_patch_sup.status_code == 409

    # Triggers SQL: inmutabilidad de valores, inmutabilidad de superseded_by_evidence_id, prohibición DELETE y anti-ciclos
    with db.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="EXTERNAL_EVIDENCE_FIELDS_ARE_IMMUTABLE"):
            conn.execute("UPDATE external_market_evidence SET observed_price_amount = '1.00' WHERE evidence_id = ?", (e1["evidence_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="SUPERSEDED_REFERENCE_IS_IMMUTABLE"):
            conn.execute("UPDATE external_market_evidence SET superseded_by_evidence_id = ? WHERE evidence_id = ?", (e3["evidence_id"], e1["evidence_id"]))
        with pytest.raises(sqlite3.IntegrityError, match="EXTERNAL_EVIDENCE_DELETE_FORBIDDEN"):
            conn.execute("DELETE FROM external_market_evidence WHERE evidence_id = ?", (e1["evidence_id"],))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE external_market_evidence SET evidence_status = 'SUPERSEDED', superseded_by_evidence_id = ? WHERE evidence_id = ?", (e1["evidence_id"], e3["evidence_id"]))


# =============================================================================
# 5. SEPARACIÓN DE CONFLICTOS, COMPARABILIDAD PRECIOS, CALIDAD, TRENDS Y SEGURIDAD LOCAL
# =============================================================================


def test_conflict_separation_quality_trends_contexts_and_local_security(tmp_path: Path) -> None:
    client, db, headers = _setup_client(tmp_path, "conflicts_sec.db")
    _seed_product(client, 111899, "CONSOLA 520")
    assert client.post("/api/v1/watchlist/111899", json={"priority": "HIGH", "watch_reason": "GATEKEEPER_APPROVED"}).status_code == 200

    # Score antes de evidencia externa (congelado)
    score_before = client.get("/api/v1/watchlist/market-validation").json()["items"][0]["dropi_score_v1"]

    now = datetime.now(timezone.utc)
    obs = format_canonical_utc(now - timedelta(minutes=10))

    # 1. Competencia baja (3 listados) + señal de ventas positiva + dos precios COMPARABLE_EXACT con dispersión > 1.50
    for payload in (
        {
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "COMPETITION_LISTINGS",
            "source_url": "https://listado.mercadolibre.com.ec/consola-520",
            "observed_at_utc": obs,
            "observed_listings_count": 3,
            "observed_sellers_count": 2,
        },
        {
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLIC_TRANSACTION_SIGNAL",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-111899-a",
            "observed_at_utc": obs,
            "public_sales_signal_tier": "LOW_1_TO_10",
        },
        {
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-111899-p1",
            "observed_at_utc": obs,
            "observed_price_amount": "20.00",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
        {
            "source_type": "MERCADOLIBRE_EC_HITL",
            "observation_type": "PUBLISHED_PRICE",
            "source_url": "https://articulo.mercadolibre.com.ec/MEC-111899-p2",
            "observed_at_utc": obs,
            "observed_price_amount": "45.00",
            "observed_currency": "USD",
            "price_presentation_comparability": "COMPARABLE_EXACT",
        },
        # Dos contextos distintos de Google Trends -> NO se agregan
        {
            "source_type": "GOOGLE_SEARCH_TRENDS_HITL",
            "observation_type": "SEARCH_INTEREST_OBSERVATION",
            "source_url": "https://trends.google.com/trends/explore?geo=EC&q=consola",
            "observed_at_utc": obs,
            "search_interest_index": 70,
            "trends_region": "EC",
            "trends_time_window": "LAST_30_DAYS",
            "trends_search_type": "WEB_SEARCH",
            "trends_term_match_type": "EXACT_PRODUCT_NAME",
            "trends_normalization_context": "SINGLE_TERM_STANDALONE",
        },
        {
            "source_type": "GOOGLE_SEARCH_TRENDS_HITL",
            "observation_type": "SEARCH_INTEREST_OBSERVATION",
            "source_url": "https://trends.google.com/trends/explore?geo=EC-P&q=consola",
            "observed_at_utc": obs,
            "search_interest_index": 25,
            "trends_region": "EC-P",
            "trends_time_window": "LAST_90_DAYS",
            "trends_search_type": "YOUTUBE_SEARCH",
            "trends_term_match_type": "GENERIC_CATEGORY_TERM",
            "trends_normalization_context": "MULTI_TERM_COMPARISON",
        },
    ):
        r = client.post("/api/v1/products/111899/external-evidence", headers=headers, json=payload)
        assert r.status_code == 200, r.text

    mv = client.get("/api/v1/watchlist/market-validation").json()
    item = mv["items"][0]
    # dropi_score_v1 permanece 100% congelado
    assert item["dropi_score_v1"] == score_before

    a = item["external_market_assessment"]
    # price_conflict = True NO contamina market_competition_status ni external_demand_status!
    assert a["price_conflict"] is True
    assert a["competition_conflict"] is False
    assert a["transaction_signal_conflict"] is False
    assert a["active_conflict_reasons"] == ["PRICE_DISPERSION_EXCEEDS_1_50"]
    assert a["market_competition_status"] == "LOW_OBSERVED"
    assert a["external_demand_status"] == "PUBLIC_SIGNAL_OBSERVED"
    assert a["demand_evidence_quality"] == "SINGLE_SOURCE_VERIFIED"
    assert a["market_validation_status"] == "CONFLICTING_EVIDENCE"
    assert len(a["trends_context_groups"]) == 2

    # Expiración calculada en lectura (sin modificar SQLite) al evaluar con now_utc futuro (+400h)
    svc = ExternalEvidenceService(db)
    future_eval = svc.get_product_evidence(111899, now_utc=now + timedelta(hours=400))
    assert future_eval.assessment.market_validation_status == "EXPIRED_EVIDENCE"
    assert all(r.effective_evidence_status == "EXPIRED" for r in future_eval.history)
    # En SQLite las filas originales siguen intactas con stored_evidence_status='OBSERVED'
    assert all(r.stored_evidence_status == "OBSERVED" for r in future_eval.history)

    # Seguridad local: Host externo -> 403, Origin externo -> 403, Sec-Fetch-Site cross-site -> 403, sin CSRF -> 403
    assert client.get("/health", headers={"Host": "evil.com"}).status_code == 403
    assert client.post("/api/v1/products/111899/external-evidence", json={}).status_code == 403  # sin X-Dropi-CSRF
    assert client.post(
        "/api/v1/products/111899/external-evidence",
        headers={**headers, "Origin": "https://attacker.example"},
        json={},
    ).status_code == 403
    assert client.post(
        "/api/v1/products/111899/external-evidence",
        headers={**headers, "Sec-Fetch-Site": "cross-site"},
        json={},
    ).status_code == 403

    # Cero scrapers / HTTP / MCP en app/ y cero innerHTML / CDN / notes en app/static/
    forbidden = ("import httpx", "from httpx", "import requests", "from requests", "import subprocess", "from subprocess", "playwright", "selenium", "bs4")
    for pyf in (PROJECT_ROOT / "app").rglob("*.py"):
        txt = pyf.read_text(encoding="utf-8")
        for bad in forbidden:
            assert bad not in txt, f"Prohibido '{bad}' en {pyf}"
    for asset in ("index.html", "app.js", "styles.css"):
        txt = (PROJECT_ROOT / "app" / "static" / asset).read_text(encoding="utf-8")
        assert "innerHTML" not in txt
        assert "http://" not in txt and "https://" not in txt
