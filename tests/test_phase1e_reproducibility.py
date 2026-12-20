from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from app.db.database import Database
from app.schemas.dropi import SnapshotIngestRequest
from app.services.comparison_service import HistoricalComparisonService
from app.services.ingest_service import IngestService
from app.services.pagination import collect_deterministic_pages
from app.services.rejection_logger import ALLOWED_REJECTION_KEYS, validate_and_filter_products


def test_deterministic_repeated_query_stability_and_multipage_partial_page_termination() -> None:
    """Verifica orden estable al repetir consulta, continuación tras página parcial (< page_size) y parada en página vacía."""
    pages_by_offset = {
        0: [{"id": 11, "name": "A"}, {"id": 463, "name": "B"}],  # < page_size (5), pero NO es el fin
        5: [{"id": 1869, "name": "C"}, {"id": 2005, "name": "D"}],
        10: [],  # Fin real de paginación
    }

    def fake_fetch(params: dict) -> list[dict]:
        assert params["order_by"] == "id"
        assert params["order_type"] == "asc"
        return list(pages_by_offset.get(params["start_data"], []))

    e1 = collect_deterministic_pages(fake_fetch, category="Tecnologia", page_size=5, max_pages=5)
    e2 = collect_deterministic_pages(fake_fetch, category="Tecnologia", page_size=5, max_pages=5)

    assert e1.stop_reason == "EMPTY_PAGE"
    assert e1.pages_requested == 3
    assert [x["id"] for x in e1.unique_items] == [11, 463, 1869, 2005]
    assert [x["id"] for x in e2.unique_items] == [11, 463, 1869, 2005]
    assert e1.duplicate_ids_across_pages == []


def test_multipage_deduplication_prevents_sqlite_duplicates_and_preserves_prior_runs(
    temp_db: Database,
    tmp_path: Path,
) -> None:
    """Deduplica IDs repetidos entre páginas, mantiene variantes por variant_id y conserva t0/t1 intactos."""
    ingest = IngestService(temp_db)

    # Capturas históricas previas t0 y t1
    t0 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {
                "source": "dropi_mcp",
                "products": [{"id": 900, "name": "Historico t0", "sale_price": "10", "stock": 50}],
            }
        )
    )
    t1 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {
                "source": "dropi_mcp",
                "products": [{"id": 900, "name": "Historico t0", "sale_price": "10", "stock": 48}],
            }
        )
    )

    # Páginas con duplicado inter-página (id=100 repetido) y producto VARIABLE
    def fetch_with_dup(params: dict) -> list[dict]:
        if params["start_data"] == 0:
            return [
                {"id": 100, "name": "Simple Dup", "sale_price": "10", "stock": 20, "variations": []},
                {
                    "id": 200,
                    "name": "Var Estable",
                    "sale_price": "15",
                    "stock": 0,
                    "variations": [
                        {"id": 2001, "sku": "V1", "stock": 30, "sale_price": "15", "attributes": [{"name": "C", "value": "A"}]},
                    ],
                },
            ]
        if params["start_data"] == 2:
            return [
                {"id": 100, "name": "Simple Dup", "sale_price": "10", "stock": 20, "variations": []},
                {"id": 300, "name": "Simple Nuevo", "sale_price": "12", "stock": 40, "variations": []},
            ]
        return []

    page_res = collect_deterministic_pages(fetch_with_dup, category="Hogar", page_size=2, max_pages=4)
    assert page_res.duplicate_ids_across_pages == [100]
    assert [x["id"] for x in page_res.unique_items] == [100, 200, 300]

    valid, rejected = validate_and_filter_products(
        page_res.unique_items,
        rejection_log_path=tmp_path / "rejections.jsonl",
        default_category="Hogar",
    )
    assert rejected == []

    e1 = ingest.ingest_snapshot(SnapshotIngestRequest.model_validate({"source": "dropi_mcp", "products": valid}))
    e2 = ingest.ingest_snapshot(SnapshotIngestRequest.model_validate({"source": "dropi_mcp", "products": valid}))

    comp = HistoricalComparisonService(temp_db).compare_runs(e1.run_id, e2.run_id)
    assert comp.counts_by_category["NO_CHANGE"] == 3  # id=100, var=2001, id=300
    assert comp.counts_by_category["VARIANT_NEW"] == 0
    assert comp.counts_by_category["VARIANT_DISAPPEARED"] == 0

    with temp_db.connection() as conn:
        # Sin duplicados en products ni product_variants
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 4  # 900, 100, 200, 300
        assert conn.execute("SELECT COUNT(*) FROM product_variants").fetchone()[0] == 1  # 2001
        # t0 y t1 intactos
        runs = {
            r["run_id"]: r["payload_sha256"]
            for r in conn.execute("SELECT run_id, payload_sha256 FROM snapshot_runs").fetchall()
        }
        assert runs[t0.run_id] == t0.payload_sha256
        assert runs[t1.run_id] == t1.payload_sha256


def test_pydantic_rejection_writes_sanitized_jsonl_without_full_payload_or_pii(
    temp_db: Database,
    tmp_path: Path,
) -> None:
    """Producto inválido (sale_price=null) nunca se persiste y escribe solo 5 campos sanitizados en JSONL."""
    log_file = tmp_path / "validation_rejections.jsonl"
    raw_batch = [
        {
            "id": 125807,
            "name": "Producto Invalido",
            "sale_price": None,
            "stock": 0,
            "categories": ["Tecnologia"],
            "customer_phone": "+593999111222",  # PII que JAMÁS debe aparecer en el log
            "variations": [],
        },
        {
            "id": 125808,
            "name": "Producto Valido",
            "sale_price": "10.00",
            "stock": 25,
            "categories": ["Tecnologia"],
            "variations": [],
        },
    ]

    valid, rejected = validate_and_filter_products(
        raw_batch,
        rejection_log_path=log_file,
        default_category="Tecnologia",
    )
    assert len(valid) == 1
    assert valid[0]["id"] == 125808
    assert len(rejected) == 1

    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert set(entry.keys()) == ALLOWED_REJECTION_KEYS
    assert entry["product_id"] == 125807
    assert entry["category"] == "Tecnologia"
    assert "sale_price" in entry["invalid_field"]
    assert "+593999111222" not in lines[0]
    assert "Producto Invalido" not in lines[0]

    # Persistir solo el válido y verificar que el inválido nunca tocó SQLite
    IngestService(temp_db).ingest_snapshot(
        SnapshotIngestRequest.model_validate({"source": "dropi_mcp", "products": valid})
    )
    with temp_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM products WHERE product_id = 125807").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM products WHERE product_id = 125808").fetchone()[0] == 1


def test_unknown_stock_null_never_produces_false_stock_decrease(temp_db: Database) -> None:
    """Valores None/desconocidos deben clasificarse como UNKNOWN_STOCK y nunca como STOCK_DECREASE."""
    ingest = IngestService(temp_db)
    r0 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {"source": "dropi_mcp", "products": [{"id": 700, "name": "Prod", "sale_price": "10", "stock": 50}]}
        )
    )
    r1 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {"source": "dropi_mcp", "products": [{"id": 700, "name": "Prod", "sale_price": "10", "stock": 50}]}
        )
    )

    comparator = HistoricalComparisonService(temp_db)
    fake_t0 = [{"product_id": 700, "variant_id": None, "name": "Prod", "product_type": "SIMPLE", "stock_qty": 50}]
    fake_t1 = [{"product_id": 700, "variant_id": None, "name": "Prod", "product_type": "SIMPLE", "stock_qty": None}]

    with patch.object(HistoricalComparisonService, "_load_run_items", side_effect=[fake_t0, fake_t1]):
        report = comparator.compare_runs(r0.run_id, r1.run_id)

    assert report.counts_by_category["UNKNOWN_STOCK"] == 1
    assert report.counts_by_category["STOCK_DECREASE"] == 0
