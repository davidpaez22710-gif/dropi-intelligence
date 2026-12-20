from __future__ import annotations

import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.db.database import Database

ComparisonCategory = Literal[
    "STOCK_INCREASE",
    "STOCK_DECREASE",
    "NO_CHANGE",
    "NEW_PRODUCT",
    "PRODUCT_NOT_RETURNED",
    "VARIANT_NEW",
    "VARIANT_DISAPPEARED",
    "PARTIAL_VARIANT_OOS",
    "FULL_PRODUCT_OOS",
    "UNKNOWN_STOCK",
]


class ComparisonEntry(BaseModel):
    product_id: int
    variant_id: int | None = None
    name: str
    product_type: Literal["SIMPLE", "VARIABLE"]
    stock_t0: int | None = None
    stock_t1: int | None = None
    delta_stock: int | None = None
    classification: ComparisonCategory
    note: str | None = None


class HistoricalComparisonReport(BaseModel):
    baseline_run_id: str
    target_run_id: str
    t0_utc: str
    t1_utc: str
    elapsed_seconds: float
    total_products_t0: int
    total_products_t1: int
    counts_by_category: dict[str, int]
    stock_increases: list[ComparisonEntry] = Field(default_factory=list)
    stock_decreases: list[ComparisonEntry] = Field(default_factory=list)
    new_products: list[ComparisonEntry] = Field(default_factory=list)
    products_not_returned: list[ComparisonEntry] = Field(default_factory=list)
    variants_new: list[ComparisonEntry] = Field(default_factory=list)
    variants_disappeared: list[ComparisonEntry] = Field(default_factory=list)
    partial_variant_oos: list[ComparisonEntry] = Field(default_factory=list)
    full_product_oos: list[ComparisonEntry] = Field(default_factory=list)
    unknown_stock: list[ComparisonEntry] = Field(default_factory=list)
    not_returned_clarification: str = (
        "PRODUCT_NOT_RETURNED indica únicamente que el producto no fue devuelto en el alcance "
        "paginado (página 1) de t1; NO implica que haya sido eliminado o pausado en Dropi."
    )
    interpretation_disclaimer: str = (
        "Toda disminución de stock constituye una señal de movimiento de inventario y nunca una venta "
        "confirmada. No se deben declarar tendencias de demanda con solo dos observaciones."
    )


class RunComparisonError(LookupError):
    """Error cuando alguno de los snapshot_runs a comparar no existe."""


class HistoricalComparisonService:
    """Compara dos corridas de snapshot (t0 vs t1) estrictamente por IDs estables (product_id, variant_id)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def compare_runs(self, baseline_run_id: str, target_run_id: str) -> HistoricalComparisonReport:
        with self.db.connection() as conn:
            run_t0 = conn.execute(
                "SELECT run_id, started_at_utc, finished_at_utc FROM snapshot_runs WHERE run_id = ?",
                (baseline_run_id,),
            ).fetchone()
            run_t1 = conn.execute(
                "SELECT run_id, started_at_utc, finished_at_utc FROM snapshot_runs WHERE run_id = ?",
                (target_run_id,),
            ).fetchone()
            if run_t0 is None:
                raise RunComparisonError(f"Baseline run '{baseline_run_id}' no encontrado.")
            if run_t1 is None:
                raise RunComparisonError(f"Target run '{target_run_id}' no encontrado.")

            t0_ts = str(run_t0["finished_at_utc"] or run_t0["started_at_utc"])
            t1_ts = str(run_t1["finished_at_utc"] or run_t1["started_at_utc"])
            elapsed_seconds = round(
                (datetime.fromisoformat(t1_ts) - datetime.fromisoformat(t0_ts)).total_seconds(),
                2,
            )

            rows_t0 = self._load_run_items(conn, baseline_run_id)
            rows_t1 = self._load_run_items(conn, target_run_id)

        prods_t0: dict[int, list[dict]] = {}
        for r in rows_t0:
            prods_t0.setdefault(r["product_id"], []).append(r)

        prods_t1: dict[int, list[dict]] = {}
        for r in rows_t1:
            prods_t1.setdefault(r["product_id"], []).append(r)

        counts: dict[str, int] = {
            "STOCK_INCREASE": 0,
            "STOCK_DECREASE": 0,
            "NO_CHANGE": 0,
            "NEW_PRODUCT": 0,
            "PRODUCT_NOT_RETURNED": 0,
            "VARIANT_NEW": 0,
            "VARIANT_DISAPPEARED": 0,
            "PARTIAL_VARIANT_OOS": 0,
            "FULL_PRODUCT_OOS": 0,
            "UNKNOWN_STOCK": 0,
        }

        stock_increases: list[ComparisonEntry] = []
        stock_decreases: list[ComparisonEntry] = []
        new_products: list[ComparisonEntry] = []
        products_not_returned: list[ComparisonEntry] = []
        variants_new: list[ComparisonEntry] = []
        variants_disappeared: list[ComparisonEntry] = []
        partial_variant_oos: list[ComparisonEntry] = []
        full_product_oos: list[ComparisonEntry] = []
        unknown_stock: list[ComparisonEntry] = []

        all_product_ids = sorted(set(prods_t0.keys()) | set(prods_t1.keys()))

        for pid in all_product_ids:
            in_t0 = pid in prods_t0
            in_t1 = pid in prods_t1

            if not in_t0 and in_t1:
                items = prods_t1[pid]
                sample = items[0]
                t1_total = self._sum_known_stock(items)
                entry = ComparisonEntry(
                    product_id=pid,
                    variant_id=None,
                    name=sample["name"],
                    product_type=sample["product_type"],
                    stock_t0=None,
                    stock_t1=t1_total,
                    delta_stock=None,
                    classification="NEW_PRODUCT",
                )
                counts["NEW_PRODUCT"] += 1
                new_products.append(entry)
                self._evaluate_oos_for_product(
                    pid=pid,
                    items=items,
                    counts=counts,
                    partial_list=partial_variant_oos,
                    full_list=full_product_oos,
                )
                continue

            if in_t0 and not in_t1:
                items = prods_t0[pid]
                sample = items[0]
                t0_total = self._sum_known_stock(items)
                entry = ComparisonEntry(
                    product_id=pid,
                    variant_id=None,
                    name=sample["name"],
                    product_type=sample["product_type"],
                    stock_t0=t0_total,
                    stock_t1=None,
                    delta_stock=None,
                    classification="PRODUCT_NOT_RETURNED",
                    note="No devuelto en el alcance paginado (página 1) de t1; no implica eliminación en Dropi.",
                )
                counts["PRODUCT_NOT_RETURNED"] += 1
                products_not_returned.append(entry)
                continue

            # Producto presente en ambos (t0 y t1): comparar por (product_id, variant_id)
            map_t0 = {r["variant_id"]: r for r in prods_t0[pid]}
            map_t1 = {r["variant_id"]: r for r in prods_t1[pid]}
            all_vids = sorted(
                set(map_t0.keys()) | set(map_t1.keys()),
                key=lambda x: (-1 if x is None else x),
            )

            for vid in all_vids:
                r0 = map_t0.get(vid)
                r1 = map_t1.get(vid)

                if r0 is None and r1 is not None:
                    entry = ComparisonEntry(
                        product_id=pid,
                        variant_id=vid,
                        name=r1["name"],
                        product_type=r1["product_type"],
                        stock_t0=None,
                        stock_t1=r1["stock_qty"],
                        delta_stock=None,
                        classification="VARIANT_NEW",
                    )
                    counts["VARIANT_NEW"] += 1
                    variants_new.append(entry)
                    continue

                if r0 is not None and r1 is None:
                    entry = ComparisonEntry(
                        product_id=pid,
                        variant_id=vid,
                        name=r0["name"],
                        product_type=r0["product_type"],
                        stock_t0=r0["stock_qty"],
                        stock_t1=None,
                        delta_stock=None,
                        classification="VARIANT_DISAPPEARED",
                    )
                    counts["VARIANT_DISAPPEARED"] += 1
                    variants_disappeared.append(entry)
                    continue

                assert r0 is not None and r1 is not None
                s0 = r0["stock_qty"]
                s1 = r1["stock_qty"]

                # Nunca tratar None como 0
                if s0 is None or s1 is None:
                    entry = ComparisonEntry(
                        product_id=pid,
                        variant_id=vid,
                        name=r1["name"],
                        product_type=r1["product_type"],
                        stock_t0=s0,
                        stock_t1=s1,
                        delta_stock=None,
                        classification="UNKNOWN_STOCK",
                    )
                    counts["UNKNOWN_STOCK"] += 1
                    unknown_stock.append(entry)
                    continue

                delta = s1 - s0
                if delta > 0:
                    entry = ComparisonEntry(
                        product_id=pid,
                        variant_id=vid,
                        name=r1["name"],
                        product_type=r1["product_type"],
                        stock_t0=s0,
                        stock_t1=s1,
                        delta_stock=delta,
                        classification="STOCK_INCREASE",
                    )
                    counts["STOCK_INCREASE"] += 1
                    stock_increases.append(entry)
                elif delta < 0:
                    entry = ComparisonEntry(
                        product_id=pid,
                        variant_id=vid,
                        name=r1["name"],
                        product_type=r1["product_type"],
                        stock_t0=s0,
                        stock_t1=s1,
                        delta_stock=delta,
                        classification="STOCK_DECREASE",
                        note="Señal de movimiento de inventario; nunca venta confirmada.",
                    )
                    counts["STOCK_DECREASE"] += 1
                    stock_decreases.append(entry)
                else:
                    counts["NO_CHANGE"] += 1

            self._evaluate_oos_for_product(
                pid=pid,
                items=prods_t1[pid],
                counts=counts,
                partial_list=partial_variant_oos,
                full_list=full_product_oos,
            )

        return HistoricalComparisonReport(
            baseline_run_id=baseline_run_id,
            target_run_id=target_run_id,
            t0_utc=t0_ts,
            t1_utc=t1_ts,
            elapsed_seconds=elapsed_seconds,
            total_products_t0=len(prods_t0),
            total_products_t1=len(prods_t1),
            counts_by_category=counts,
            stock_increases=stock_increases,
            stock_decreases=stock_decreases,
            new_products=new_products,
            products_not_returned=products_not_returned,
            variants_new=variants_new,
            variants_disappeared=variants_disappeared,
            partial_variant_oos=partial_variant_oos,
            full_product_oos=full_product_oos,
            unknown_stock=unknown_stock,
        )

    @staticmethod
    def _sum_known_stock(items: list[dict]) -> int | None:
        if any(r["stock_qty"] is None for r in items):
            return None
        return sum(int(r["stock_qty"]) for r in items)

    @staticmethod
    def _evaluate_oos_for_product(
        *,
        pid: int,
        items: list[dict],
        counts: dict[str, int],
        partial_list: list[ComparisonEntry],
        full_list: list[ComparisonEntry],
    ) -> None:
        if not items or any(r["stock_qty"] is None for r in items):
            return
        sample = items[0]
        ptype: Literal["SIMPLE", "VARIABLE"] = sample["product_type"]
        total_stock = sum(int(r["stock_qty"]) for r in items)

        if total_stock == 0:
            counts["FULL_PRODUCT_OOS"] += 1
            full_list.append(
                ComparisonEntry(
                    product_id=pid,
                    variant_id=None,
                    name=sample["name"],
                    product_type=ptype,
                    stock_t1=0,
                    classification="FULL_PRODUCT_OOS",
                )
            )
        elif ptype == "VARIABLE":
            oos_vars = [r for r in items if int(r["stock_qty"]) == 0]
            if oos_vars:
                counts["PARTIAL_VARIANT_OOS"] += 1
                partial_list.append(
                    ComparisonEntry(
                        product_id=pid,
                        variant_id=None,
                        name=sample["name"],
                        product_type="VARIABLE",
                        stock_t1=total_stock,
                        classification="PARTIAL_VARIANT_OOS",
                        note=f"{len(oos_vars)} de {len(items)} variantes agotadas.",
                    )
                )

    @staticmethod
    def _load_run_items(conn, run_id: str) -> list[dict]:
        rows = conn.execute(
            """
            SELECT ss.product_id, ss.variant_id, p.name, p.product_type, ss.stock_qty
            FROM stock_snapshots ss
            JOIN products p ON p.product_id = ss.product_id
            WHERE ss.run_id = ?
            ORDER BY ss.product_id ASC, ss.variant_id ASC
            """,
            (run_id,),
        ).fetchall()
        return [
            {
                "product_id": int(r["product_id"]),
                "variant_id": int(r["variant_id"]) if r["variant_id"] is not None else None,
                "name": str(r["name"]),
                "product_type": r["product_type"],
                "stock_qty": int(r["stock_qty"]) if r["stock_qty"] is not None else None,
            }
            for r in rows
        ]

    def compare_runs_detailed(self, baseline_run_id: str, target_run_id: str):
        """Comparación longitudinal completa de Fase 2A (v4.2) con comparabilidad por categoría."""
        from app.schemas.phase2a import (
            CategoryComparabilityItem,
            ComparabilityWarning,
            RunCaptureMetadataView,
            RunComparabilityReport,
            RunCompareResponse,
            ServerMetadataVerification,
        )

        base = self.compare_runs(baseline_run_id, target_run_id)

        with self.db.connection() as conn:
            r0_meta, r0_cats, r0_schema, r0_actual = self._load_run_metadata(conn, baseline_run_id)
            r1_meta, r1_cats, r1_schema, r1_actual = self._load_run_metadata(conn, target_run_id)

        b_view = self._build_metadata_view(r0_meta, r0_cats, r0_schema)
        t_view = self._build_metadata_view(r1_meta, r1_cats, r1_schema)

        b_declared_sum = sum(c["items_received"] for c in r0_cats.values()) if r0_cats else None
        t_declared_sum = sum(c["items_received"] for c in r1_cats.values()) if r1_cats else None
        arith_ok: bool | None = None
        if r0_cats and r1_cats:
            arith_ok = all(
                (c["pages_succeeded"] + c["pages_failed"] == c["pages_requested"])
                for c in list(r0_cats.values()) + list(r1_cats.values())
            )

        warnings: list[ComparabilityWarning] = []
        cat_items: list[CategoryComparabilityItem] = []
        status: Literal["COMPARABLE", "COMPARABLE_WITH_WARNINGS", "INCOMPATIBLE_OR_UNKNOWN"] = "COMPARABLE"

        # 1. Legacy o sin metadatos de categoría -> INCOMPATIBLE_OR_UNKNOWN
        if r0_meta is None or r1_meta is None or len(r0_cats) == 0 or len(r1_cats) == 0:
            status = "INCOMPATIBLE_OR_UNKNOWN"
            warnings.append(
                ComparabilityWarning(
                    code="LEGACY_OR_EMPTY_METADATA",
                    detail=(
                        "Una o ambas corridas carecen de metadatos de captura o tienen 0 categorías registradas "
                        "(corridas legacy t0/t1/e1/e2 o metadatos incompletos). Prohibido interpretar como altas/bajas del catálogo."
                    ),
                )
            )
        else:
            # 2. Validación de configuración global
            if (
                r0_schema != r1_schema
                or r0_meta["procedure_version"] != r1_meta["procedure_version"]
                or r0_meta["order_by"] != r1_meta["order_by"]
                or r0_meta["order_type"] != r1_meta["order_type"]
                or r0_meta["normalized_filters_json"] != r1_meta["normalized_filters_json"]
            ):
                status = "INCOMPATIBLE_OR_UNKNOWN"
                warnings.append(
                    ComparabilityWarning(
                        code="CAPTURE_CONFIG_MISMATCH",
                        detail="Difieren parámetros de captura (ordenación, filtros, schema_version o procedure_version).",
                    )
                )

            if r0_meta["retries_affecting_integrity"] > 0 or r1_meta["retries_affecting_integrity"] > 0:
                status = "INCOMPATIBLE_OR_UNKNOWN"
                warnings.append(
                    ComparabilityWarning(
                        code="RETRIES_AFFECTED_INTEGRITY",
                        detail="Una o ambas corridas registraron reintentos que afectan la integridad de la captura.",
                    )
                )

            # 3. Evaluación por categoría
            all_cat_ids = sorted(set(r0_cats.keys()) | set(r1_cats.keys()))
            for cid in all_cat_ids:
                c0 = r0_cats.get(cid)
                c1 = r1_cats.get(cid)
                cname = (c1 or c0)["category_name"]
                reasons: list[str] = []
                cat_status: Literal["COMPARABLE", "COMPARABLE_WITH_WARNINGS", "INCOMPATIBLE_OR_UNKNOWN"] = "COMPARABLE"

                if c0 is None or c1 is None:
                    cat_status = "INCOMPATIBLE_OR_UNKNOWN"
                    reasons.append("CATEGORY_SET_MISMATCH: categoría presente solo en una corrida.")
                else:
                    if (
                        c0["pages_failed"] > 0
                        or c1["pages_failed"] > 0
                        or c0["errors_count"] > 0
                        or c1["errors_count"] > 0
                        or c0["stop_reason"] == "FAILED"
                        or c1["stop_reason"] == "FAILED"
                        or c0["scope_completeness"] == "INCOMPLETE_ERROR"
                        or c1["scope_completeness"] == "INCOMPLETE_ERROR"
                    ):
                        cat_status = "INCOMPATIBLE_OR_UNKNOWN"
                        reasons.append("CATEGORY_INTEGRITY_FAILURE: categoría con páginas fallidas o errores.")
                    elif (
                        c0["scope_completeness"] == "COMPLETE_EMPTY_PAGE"
                        and c1["scope_completeness"] == "COMPLETE_EMPTY_PAGE"
                    ):
                        cat_status = "COMPARABLE"
                    elif (
                        c0["scope_completeness"] == "PARTIAL_CAP"
                        and c1["scope_completeness"] == "PARTIAL_CAP"
                        and r0_meta["order_by"] == "id"
                        and r0_meta["order_type"] == "asc"
                        and r1_meta["order_by"] == "id"
                        and r1_meta["order_type"] == "asc"
                        and r0_meta["page_size"] == r1_meta["page_size"]
                        and r0_meta["page_size"] is not None
                        and c0["pages_succeeded"] == c1["pages_succeeded"]
                    ):
                        cat_status = "COMPARABLE_WITH_WARNINGS"
                        reasons.append(
                            "DECLARED_PARTIAL_COMMON_WINDOW: ambas corridas declararon misma ventana parcial "
                            "(order_by=id asc, mismo page_size y pages_succeeded); cobertura externa no certificada."
                        )
                    else:
                        cat_status = "INCOMPATIBLE_OR_UNKNOWN"
                        reasons.append(
                            "UNVERIFIABLE_COMMON_PREFIX: alcance parcial distinto o no determinista sin procedencia por página."
                        )

                cat_items.append(
                    CategoryComparabilityItem(
                        category_id=cid,
                        category_name=cname,
                        status=cat_status,
                        reasons=reasons,
                    )
                )

                if cat_status == "INCOMPATIBLE_OR_UNKNOWN":
                    status = "INCOMPATIBLE_OR_UNKNOWN"
                elif cat_status == "COMPARABLE_WITH_WARNINGS" and status != "INCOMPATIBLE_OR_UNKNOWN":
                    status = "COMPARABLE_WITH_WARNINGS"

            if status == "COMPARABLE_WITH_WARNINGS":
                warnings.append(
                    ComparabilityWarning(
                        code="PARTIAL_SCOPE_EXTERNAL_UNVERIFIED",
                        detail=(
                            "Comparación acotada exclusivamente a los registros efectivamente observados en la ventana "
                            "parcial declarada. No certifica inmutabilidad del catálogo completo ni prueba eliminaciones en Dropi."
                        ),
                    )
                )

        interpretation_allowed = status != "INCOMPATIBLE_OR_UNKNOWN"

        # Separación estricta de unidades de conteo (v4.2)
        counts_by_change_type = {
            k: base.counts_by_category[k]
            for k in (
                "STOCK_INCREASE",
                "STOCK_DECREASE",
                "NO_CHANGE",
                "NEW_PRODUCT",
                "PRODUCT_NOT_RETURNED",
                "VARIANT_NEW",
                "VARIANT_DISAPPEARED",
                "UNKNOWN_STOCK",
            )
        }

        partial_oos_count = base.counts_by_category["PARTIAL_VARIANT_OOS"]
        full_oos_count = base.counts_by_category["FULL_PRODUCT_OOS"]
        unknown_prod_count = len({e.product_id for e in base.unknown_stock})
        in_stock_prods = max(0, base.total_products_t1 - partial_oos_count - full_oos_count - unknown_prod_count)
        counts_by_product_availability_state = {
            "IN_STOCK": in_stock_prods,
            "PARTIAL_VARIANT_OOS": partial_oos_count,
            "FULL_PRODUCT_OOS": full_oos_count,
            "UNKNOWN_STOCK": unknown_prod_count,
        }

        if not interpretation_allowed:
            scope_framing = (
                "interpretation_allowed=false: diferencias observadas entre dos alcances no comparables o sin metadatos; "
                "prohibido declarar altas, bajas o tendencias reales en Dropi."
            )
        elif status == "COMPARABLE_WITH_WARNINGS":
            scope_framing = (
                "COMPARABLE_WITH_WARNINGS: válido únicamente para cambios observados en los registros presentes en la "
                "ventana parcial declarada. Cobertura externa no certificada; ausencia de producto no prueba eliminación."
            )
        else:
            scope_framing = (
                "COMPARABLE (alcance declarado por cliente, no certificado externamente): toda disminución de stock "
                "constituye señal de movimiento de inventario y nunca una venta confirmada."
            )

        comparability = RunComparabilityReport(
            status=status,
            metadata_origin="DECLARED",
            external_completeness_certified=False,
            baseline_metadata=b_view,
            target_metadata=t_view,
            server_verification=ServerMetadataVerification(
                baseline_declared_items_sum=b_declared_sum,
                baseline_actual_ingested=r0_actual,
                target_declared_items_sum=t_declared_sum,
                target_actual_ingested=r1_actual,
                arithmetic_consistent=arith_ok,
            ),
            category_comparability=cat_items,
            warnings=warnings,
        )

        return RunCompareResponse(
            baseline_run_id=base.baseline_run_id,
            target_run_id=base.target_run_id,
            t0_utc=base.t0_utc,
            t1_utc=base.t1_utc,
            elapsed_seconds=base.elapsed_seconds,
            interpretation_allowed=interpretation_allowed,
            comparability=comparability,
            total_products_t0=base.total_products_t0,
            total_products_t1=base.total_products_t1,
            counts_by_change_type=counts_by_change_type,
            counts_by_product_availability_state=counts_by_product_availability_state,
            stock_increases=base.stock_increases,
            stock_decreases=base.stock_decreases,
            new_products=base.new_products,
            products_not_returned=base.products_not_returned,
            variants_new=base.variants_new,
            variants_disappeared=base.variants_disappeared,
            partial_variant_oos=base.partial_variant_oos,
            full_product_oos=base.full_product_oos,
            unknown_stock=base.unknown_stock,
            scope_framing_notice=scope_framing,
            not_returned_clarification=base.not_returned_clarification,
            interpretation_disclaimer=base.interpretation_disclaimer,
        )

    @staticmethod
    def _load_run_metadata(conn, run_id: str):
        run_row = conn.execute(
            "SELECT schema_version, items_ingested FROM snapshot_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        schema_version = str(run_row["schema_version"]) if run_row else "UNKNOWN"
        actual_products = int(
            conn.execute(
                "SELECT COUNT(DISTINCT product_id) FROM stock_snapshots WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]
        )
        meta_row = conn.execute(
            """
            SELECT procedure_version, order_by, order_type, page_size,
                   normalized_filters_json, retries_affecting_integrity
            FROM snapshot_run_metadata
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        cat_rows = conn.execute(
            """
            SELECT category_id, category_name, pages_requested, pages_succeeded,
                   pages_failed, items_received, errors_count, retries_count,
                   stop_reason, scope_completeness
            FROM snapshot_run_category_results
            WHERE run_id = ?
            ORDER BY category_id ASC
            """,
            (run_id,),
        ).fetchall()
        cats = {int(r["category_id"]): dict(r) for r in cat_rows}
        return (dict(meta_row) if meta_row else None), cats, schema_version, actual_products

    @staticmethod
    def _build_metadata_view(meta: dict | None, cats: dict[int, dict], schema_version: str):
        from app.schemas.phase2a import RunCaptureMetadataView

        if meta is None:
            return RunCaptureMetadataView(schema_version=schema_version, categories_count=len(cats))
        return RunCaptureMetadataView(
            procedure_version=meta["procedure_version"],
            order_by=meta["order_by"] if meta["order_by"] is not None else "UNKNOWN",
            order_type=meta["order_type"] if meta["order_type"] is not None else "UNKNOWN",
            page_size=meta["page_size"] if meta["page_size"] is not None else "UNKNOWN",
            schema_version=schema_version,
            normalized_filters=json.loads(meta["normalized_filters_json"]),
            retries_affecting_integrity=int(meta["retries_affecting_integrity"]),
            categories_count=len(cats),
        )
