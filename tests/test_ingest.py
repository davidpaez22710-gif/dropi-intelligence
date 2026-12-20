from __future__ import annotations

import sqlite3
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

from app.db.database import Database
from app.schemas.dropi import SnapshotIngestRequest
from app.services.ingest_service import IngestService


def test_health_confirms_sqlite_wal_and_foreign_keys(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["bind_host"] == "127.0.0.1"
    assert body["sqlite_journal_mode"].lower() == "wal"
    assert body["sqlite_foreign_keys"] is True
    assert body["mcp_read_only_allowlist_count"] == 8
    assert body["same_warehouse_bundles_enabled"] is False
    assert body["customer_fingerprint_enabled"] is False


def test_ingest_variable_product_ignores_root_stock_and_tracks_decrease_signal(temp_db: Database) -> None:
    """Verifica ingesta VARIABLE con raíz 0, histórico por variante y señal INVENTORY_DECREASE_SIGNAL."""
    service = IngestService(temp_db)

    snap1 = SnapshotIngestRequest.model_validate(
        {
            "source": "dropi_mcp",
            "products": [
                {
                    "id": 157216,
                    "sku": "ROOT-157216",
                    "name": "BODY SHAPER EJEMPLO",
                    "sale_price": "7.00",
                    "suggested_price": None,
                    "stock": 0,  # Debe ignorarse
                    "supplier_id": 1095,
                    "categories": ["Moda"],
                    "variations": [
                        {"id": 59490, "sku": "BG-L", "stock": 73, "sale_price": "7.00", "suggested_price": "15.00", "attributes": [{"name": "TALLA", "value": "L"}]},
                        {"id": 59488, "sku": "BG-M", "stock": 0, "sale_price": "7.00", "suggested_price": "15.00", "attributes": [{"name": "TALLA", "value": "M"}]},
                    ],
                }
            ],
        }
    )
    r1 = service.ingest_snapshot(snap1)
    assert r1.status == "COMPLETED"
    assert r1.products_ingested == 1
    assert r1.variants_ingested == 2
    assert len(r1.payload_sha256) == 64
    assert r1.inventory_decrease_signals == 0

    # Segundo snapshot con caída de stock en variante 59490 (73 -> 65)
    snap2 = SnapshotIngestRequest.model_validate(
        {
            "source": "dropi_mcp",
            "products": [
                {
                    "id": 157216,
                    "sku": "ROOT-157216",
                    "name": "BODY SHAPER EJEMPLO",
                    "sale_price": "7.00",
                    "suggested_price": None,
                    "stock": 0,
                    "supplier_id": 1095,
                    "categories": ["Moda"],
                    "variations": [
                        {"id": 59490, "sku": "BG-L", "stock": 65, "sale_price": "7.00", "suggested_price": "15.00", "attributes": [{"name": "TALLA", "value": "L"}]},
                        {"id": 59488, "sku": "BG-M", "stock": 0, "sale_price": "7.00", "suggested_price": "15.00", "attributes": [{"name": "TALLA", "value": "M"}]},
                    ],
                }
            ],
        }
    )
    r2 = service.ingest_snapshot(snap2)
    assert r2.inventory_decrease_signals == 1

    with temp_db.connection() as conn:
        prod = conn.execute("SELECT * FROM products WHERE product_id = 157216").fetchone()
        assert prod["product_type"] == "VARIABLE"
        assert prod["supplier_name"] == "UNKNOWN"
        assert prod["warehouse_id"] == "UNKNOWN"
        assert prod["origin_city"] == "UNKNOWN"

        # No debe existir ninguna fila de stock_snapshots con variant_id IS NULL para un VARIABLE
        root_snaps = conn.execute(
            "SELECT COUNT(*) FROM stock_snapshots WHERE product_id = 157216 AND variant_id IS NULL"
        ).fetchone()[0]
        assert root_snaps == 0

        latest_var = conn.execute(
            """
            SELECT stock_qty, delta_stock, inventory_signal
            FROM stock_snapshots
            WHERE product_id = 157216 AND variant_id = 59490
            ORDER BY snapshot_id DESC
            LIMIT 1
            """
        ).fetchone()
        assert latest_var["stock_qty"] == 65
        assert latest_var["delta_stock"] == -8
        assert latest_var["inventory_signal"] == "INVENTORY_DECREASE_SIGNAL"


def test_status_sanitization_strips_crlf(temp_db: Database) -> None:
    """Caso real observado en Laarcourier: 'ENVÍO LISTO EN OFICINA\\r\\n' debe sanitizarse limpiamente."""
    service = IngestService(temp_db)
    payload = SnapshotIngestRequest.model_validate(
        {
            "source": "dropi_mcp",
            "statuses": [
                {
                    "id": "ENVÍO LISTO EN OFICINA\r\n",
                    "name": "ENVÍO LISTO EN OFICINA\r\n",
                    "company": "Laarcourier\r\n",
                }
            ],
        }
    )
    res = service.ingest_snapshot(payload)
    assert res.statuses_ingested == 1

    with temp_db.connection() as conn:
        row = conn.execute("SELECT status_id, status_name, company FROM order_statuses").fetchone()
        assert row["status_id"] == "ENVÍO LISTO EN OFICINA"
        assert row["status_name"] == "ENVÍO LISTO EN OFICINA"
        assert row["company"] == "Laarcourier"
        assert "\r" not in row["status_name"]
        assert "\n" not in row["status_name"]


def test_atomic_rollback_on_corrupt_or_failing_ingest(temp_db: Database, client: TestClient) -> None:
    """Verifica rechazo 422 ante payload corrupto y rollback atómico total ante fallo en mitad de transacción."""
    # 1) Payload corrupto (stock negativo) rechazado por Pydantic v2 sin tocar BD
    bad_res = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                {"id": 1, "name": "Producto Corrupto", "sale_price": "10.00", "stock": -5}
            ],
        },
    )
    assert bad_res.status_code == 422

    # 2) Error de integridad en mitad de la transacción (cotización para product_id inexistente -> FK failure)
    service = IngestService(temp_db)
    payload_fk_fail = SnapshotIngestRequest.model_validate(
        {
            "source": "dropi_mcp",
            "products": [
                {"id": 1001, "name": "Producto Válido Previo al Fallo", "sale_price": "10.00", "stock": 50}
            ],
            "shipping_quotes": [
                {
                    "product_id": 999999,  # No existe en products -> dispara FOREIGN KEY constraint failed
                    "city_id": 802,
                    "city_name": "QUITO",
                    "carriers": [{"carrier": "GINTRACOM", "shipping_cost": "5.34"}],
                }
            ],
        }
    )

    with pytest.raises(sqlite3.IntegrityError):
        service.ingest_snapshot(payload_fk_fail)

    # Confirmar rollback completo: 0 filas persistidas en snapshot_runs, products y stock_snapshots
    with temp_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM snapshot_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM stock_snapshots").fetchone()[0] == 0
