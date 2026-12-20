from __future__ import annotations

import pytest

from app.db.database import Database
from app.schemas.dropi import SnapshotIngestRequest
from app.services.comparison_service import HistoricalComparisonService, RunComparisonError
from app.services.ingest_service import IngestService


def test_historical_comparison_classifies_all_inventory_transitions_by_stable_ids(temp_db: Database) -> None:
    ingest = IngestService(temp_db)
    comparator = HistoricalComparisonService(temp_db)

    # Snapshot t0
    r0 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {
                "source": "dropi_mcp",
                "products": [
                    {"id": 10, "name": "Prod Decrease", "sale_price": "10", "stock": 50, "variations": []},
                    {"id": 20, "name": "Prod Increase", "sale_price": "10", "stock": 30, "variations": []},
                    {"id": 30, "name": "Prod No Change", "sale_price": "10", "stock": 40, "variations": []},
                    {"id": 40, "name": "Prod Not Returned In t1", "sale_price": "10", "stock": 25, "variations": []},
                    {
                        "id": 50,
                        "name": "Prod Variable",
                        "sale_price": "15",
                        "stock": 0,
                        "variations": [
                            {"id": 501, "sku": "V1", "stock": 10, "sale_price": "15", "attributes": [{"name": "T", "value": "M"}]},
                            {"id": 502, "sku": "V2", "stock": 5, "sale_price": "15", "attributes": [{"name": "T", "value": "L"}]},
                        ],
                    },
                ],
            }
        )
    )

    # Snapshot t1 (mismo ID con nombre distinto para confirmar emparejamiento por ID, no por nombre)
    r1 = ingest.ingest_snapshot(
        SnapshotIngestRequest.model_validate(
            {
                "source": "dropi_mcp",
                "products": [
                    {"id": 10, "name": "Prod Decrease RENOMBRADO", "sale_price": "10", "stock": 42, "variations": []},
                    {"id": 20, "name": "Prod Increase", "sale_price": "10", "stock": 45, "variations": []},
                    {"id": 30, "name": "Prod No Change", "sale_price": "10", "stock": 40, "variations": []},
                    {"id": 60, "name": "Prod Nuevo en t1", "sale_price": "12", "stock": 0, "variations": []},
                    {
                        "id": 50,
                        "name": "Prod Variable",
                        "sale_price": "15",
                        "stock": 0,
                        "variations": [
                            {"id": 501, "sku": "V1", "stock": 0, "sale_price": "15", "attributes": [{"name": "T", "value": "M"}]},
                            # 502 desaparece en t1; 503 es nueva
                            {"id": 503, "sku": "V3", "stock": 12, "sale_price": "15", "attributes": [{"name": "T", "value": "XL"}]},
                        ],
                    },
                ],
            }
        )
    )

    report = comparator.compare_runs(r0.run_id, r1.run_id)
    assert report.total_products_t0 == 5
    assert report.total_products_t1 == 5
    assert report.counts_by_category["STOCK_DECREASE"] == 2  # id=10 (-8) y var 501 (-10)
    assert report.counts_by_category["STOCK_INCREASE"] == 1  # id=20 (+15)
    assert report.counts_by_category["NO_CHANGE"] == 1  # id=30
    assert report.counts_by_category["NEW_PRODUCT"] == 1  # id=60
    assert report.counts_by_category["PRODUCT_NOT_RETURNED"] == 1  # id=40
    assert report.counts_by_category["VARIANT_NEW"] == 1  # var 503
    assert report.counts_by_category["VARIANT_DISAPPEARED"] == 1  # var 502
    assert report.counts_by_category["PARTIAL_VARIANT_OOS"] == 1  # id=50 (var 501=0, var 503=12)
    assert report.counts_by_category["FULL_PRODUCT_OOS"] == 1  # id=60 (stock=0)
    assert report.counts_by_category["UNKNOWN_STOCK"] == 0
    assert "página 1" in report.not_returned_clarification
    assert "nunca una venta confirmada" in report.interpretation_disclaimer


def test_historical_comparison_missing_run_raises(temp_db: Database) -> None:
    comparator = HistoricalComparisonService(temp_db)
    with pytest.raises(RunComparisonError):
        comparator.compare_runs("missing-t0", "missing-t1")
