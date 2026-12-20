from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from app.config import Settings, settings as default_settings
from app.db.database import Database
from app.schemas.cod_simulator import CodSensitivityRequest, CodSensitivityResponse
from app.schemas.dashboard import (
    AuditLogResponse,
    DashboardSummaryResponse,
    ProductDetailResponse,
    ProductSimulateRequest,
    ProductSimulateResponse,
    SnapshotRunDetailResponse,
    SnapshotRunsResponse,
)
from app.schemas.dropi import SnapshotIngestRequest, SnapshotIngestResponse
from app.schemas.phase2a import (
    QuotePlanResponse,
    RunCompareResponse,
    WatchlistDeleteResponse,
    WatchlistItemResponse,
    WatchlistListResponse,
    WatchlistPriority,
    WatchlistReason,
    WatchlistUpsertRequest,
)
from app.schemas.phase2b import (
    CsrfTokenResponse,
    ExternalEvidenceCreateRequest,
    ExternalEvidenceRecord,
    ExternalEvidenceStatusPatchRequest,
    ProductExternalEvidenceResponse,
    WatchlistMarketValidationResponse,
)
from app.schemas.radar import RadarOpportunitiesResponse
from app.security.allowlist import ALLOWED_MCP_TOOLS
from app.services.cod_simulator_service import simulate_cod_sensitivity
from app.services.comparison_service import HistoricalComparisonService, RunComparisonError
from app.services.dashboard_service import (
    DashboardQueryService,
    ProductNotFoundError,
    RunNotFoundError,
)
from app.services.external_evidence_service import (
    EvidenceNotFoundError,
    EvidenceTransitionConflictError,
    ExternalEvidenceService,
)
from app.services.ingest_service import AttributionConflictError, IngestService
from app.services.research_links_service import ResearchLinksBundle, build_ecuador_research_links
from app.services.scoring import ScoringService
from app.services.watchlist_service import (
    VariantNotFoundError,
    WatchlistConflictError,
    WatchlistService,
)

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", default_settings)


@router.get("/", include_in_schema=False)
def serve_panel() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Panel web no encontrado.")
    return FileResponse(index_path, media_type="text/html; charset=utf-8")


@router.get("/health", tags=["system"])
def health_check(db: Database = Depends(get_db), cfg: Settings = Depends(get_settings)) -> dict:
    with db.connection() as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    return {
        "status": "ok",
        "app": cfg.app_name,
        "version": cfg.app_version,
        "bind_host": cfg.host,
        "sqlite_journal_mode": journal_mode,
        "sqlite_foreign_keys": bool(foreign_keys),
        "mcp_read_only_allowlist_count": len(ALLOWED_MCP_TOOLS),
        "same_warehouse_bundles_enabled": cfg.enable_same_warehouse_bundles,
        "customer_fingerprint_enabled": cfg.enable_customer_fingerprint,
    }


@router.get(
    "/api/v1/dashboard/summary",
    response_model=DashboardSummaryResponse,
    tags=["dashboard"],
)
def get_dashboard_summary(
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> DashboardSummaryResponse:
    return DashboardQueryService(db=db, cfg=cfg).get_dashboard_summary()


@router.post(
    "/api/v1/ingest/snapshot",
    response_model=SnapshotIngestResponse,
    tags=["ingest"],
)
def ingest_snapshot(
    payload: SnapshotIngestRequest,
    db: Database = Depends(get_db),
) -> SnapshotIngestResponse:
    service = IngestService(db)
    try:
        return service.ingest_snapshot(payload)
    except AttributionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/api/v1/radar/opportunities",
    response_model=RadarOpportunitiesResponse,
    tags=["radar"],
)
def get_radar_opportunities(
    include_rejected: bool = Query(
        default=False,
        description="Si es true, incluye también productos descartados por Hard Gatekeeper.",
    ),
    rejection_reason: str | None = Query(
        default=None,
        description="Filtra por código determinista de descarte (ej. INSUFFICIENT_NET_MARGIN, LOW_STOCK, UNKNOWN_SHIPPING).",
    ),
    search: str | None = Query(
        default=None,
        description="Búsqueda por product_id o nombre de producto.",
    ),
    sort_by: Literal["score", "net_margin", "net_profit", "stock", "suggested_price"] = Query(
        default="score",
        description="Campo de ordenamiento.",
    ),
    sort_dir: Literal["desc", "asc"] = Query(
        default="desc",
        description="Dirección de ordenamiento.",
    ),
    return_rate: Decimal | None = Query(
        default=None,
        ge=Decimal("0"),
        lt=Decimal("1"),
        description="Tasa estimada de devoluciones COD (ej. 0.20 = 20%).",
    ),
    estimated_cpa_usd: Decimal | None = Query(
        default=None,
        ge=Decimal("0"),
        description="CPA estimado en USD.",
    ),
    cod_fees_usd: Decimal | None = Query(
        default=None,
        ge=Decimal("0"),
        description="Comisiones y costos variables COD por pedido en USD.",
    ),
    projected_price_usd: Decimal | None = Query(
        default=None,
        gt=Decimal("0"),
        description="Precio de venta proyectado opcional en USD para simulación.",
    ),
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> RadarOpportunitiesResponse:
    service = ScoringService(db=db, cfg=cfg)
    return service.evaluate_opportunities(
        include_rejected=include_rejected,
        return_rate=return_rate,
        estimated_cpa_usd=estimated_cpa_usd,
        cod_fees_usd=cod_fees_usd,
        projected_price_override_usd=projected_price_usd,
        rejection_reason=rejection_reason,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )


@router.get(
    "/api/v1/products/{product_id}",
    response_model=ProductDetailResponse,
    tags=["products"],
)
def get_product_detail(
    product_id: int,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> ProductDetailResponse:
    try:
        return DashboardQueryService(db=db, cfg=cfg).get_product_detail(product_id)
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/api/v1/products/{product_id}/simulate",
    response_model=ProductSimulateResponse,
    tags=["products"],
)
def simulate_product(
    product_id: int,
    payload: ProductSimulateRequest,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> ProductSimulateResponse:
    try:
        return DashboardQueryService(db=db, cfg=cfg).simulate_product(product_id, payload)
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/api/v1/runs",
    response_model=SnapshotRunsResponse,
    tags=["runs"],
)
def list_snapshot_runs(
    limit: int = Query(default=50, ge=1, le=200),
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> SnapshotRunsResponse:
    return DashboardQueryService(db=db, cfg=cfg).list_runs(limit=limit)


@router.get(
    "/api/v1/runs/{run_id}",
    response_model=SnapshotRunDetailResponse,
    tags=["runs"],
)
def get_snapshot_run_detail(
    run_id: str,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> SnapshotRunDetailResponse:
    try:
        return DashboardQueryService(db=db, cfg=cfg).get_run_detail(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/api/v1/audit",
    response_model=AuditLogResponse,
    tags=["audit"],
)
def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> AuditLogResponse:
    return DashboardQueryService(db=db, cfg=cfg).list_audit_logs(limit=limit)


@router.get(
    "/api/v1/compare",
    response_model=RunCompareResponse,
    tags=["compare"],
)
def compare_snapshot_runs(
    baseline_run_id: str = Query(..., min_length=1),
    target_run_id: str = Query(..., min_length=1),
    db: Database = Depends(get_db),
) -> RunCompareResponse:
    b_id = baseline_run_id.strip()
    t_id = target_run_id.strip()
    if not b_id or not t_id:
        raise HTTPException(status_code=422, detail="baseline_run_id y target_run_id son obligatorios.")
    if b_id == t_id:
        raise HTTPException(
            status_code=422,
            detail="baseline_run_id y target_run_id no pueden ser idénticos.",
        )
    try:
        return HistoricalComparisonService(db).compare_runs_detailed(b_id, t_id)
    except RunComparisonError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/api/v1/watchlist",
    response_model=WatchlistListResponse,
    tags=["watchlist"],
)
def list_watchlist(
    priority: WatchlistPriority | None = Query(default=None),
    watch_reason: WatchlistReason | None = Query(default=None),
    only_pending_quotes: bool = Query(default=False),
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> WatchlistListResponse:
    return WatchlistService(db=db, cfg=cfg).list_items(
        priority=priority,
        watch_reason=watch_reason,
        only_pending_quotes=only_pending_quotes,
    )


@router.get(
    "/api/v1/watchlist/quote-plan",
    response_model=QuotePlanResponse,
    tags=["watchlist"],
)
def get_watchlist_quote_plan(
    max_calls_per_batch: int = Query(default=4, ge=2, le=4),
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> QuotePlanResponse:
    return WatchlistService(db=db, cfg=cfg).build_quote_plan(max_calls_per_batch=max_calls_per_batch)


@router.post(
    "/api/v1/watchlist/{product_id}",
    response_model=WatchlistItemResponse,
    tags=["watchlist"],
)
def upsert_watchlist_item(
    product_id: int,
    payload: WatchlistUpsertRequest,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> WatchlistItemResponse:
    try:
        return WatchlistService(db=db, cfg=cfg).upsert_item(product_id, payload)
    except (ProductNotFoundError, VariantNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WatchlistConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete(
    "/api/v1/watchlist/{product_id}",
    response_model=WatchlistDeleteResponse,
    tags=["watchlist"],
)
def delete_watchlist_item(
    product_id: int,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> WatchlistDeleteResponse:
    return WatchlistService(db=db, cfg=cfg).delete_item(product_id)


@router.get(
    "/api/v1/session/csrf",
    response_model=CsrfTokenResponse,
    tags=["security"],
)
def get_local_csrf_token(request: Request, response: Response) -> CsrfTokenResponse:
    response.headers["Cache-Control"] = "no-store"
    return CsrfTokenResponse(csrf_token=str(request.app.state.csrf_token))


@router.post(
    "/api/v1/cod-simulator/simulate",
    response_model=CodSensitivityResponse,
    tags=["cod_simulator"],
)
def simulate_cod_sensitivity_endpoint(
    payload: CodSensitivityRequest,
) -> CodSensitivityResponse:
    """Simulador determinista de sensibilidad COD en memoria (Decimal, cero escrituras SQLite)."""
    return simulate_cod_sensitivity(payload)


@router.get(
    "/api/v1/research-links",
    response_model=ResearchLinksBundle,
    tags=["external_evidence"],
)
def get_ecuador_research_links(
    q: str = Query(default="", max_length=160),
) -> ResearchLinksBundle:
    """Helper stateless de solo lectura para generar enlaces HITL Ecuador sin tocar SQLite."""
    return build_ecuador_research_links(q)


@router.get(
    "/api/v1/watchlist/market-validation",
    response_model=WatchlistMarketValidationResponse,
    tags=["external_evidence"],
)
def get_watchlist_market_validation(
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> WatchlistMarketValidationResponse:
    return ExternalEvidenceService(db=db, cfg=cfg).get_watchlist_market_validation()


@router.get(
    "/api/v1/products/{product_id}/external-evidence",
    response_model=ProductExternalEvidenceResponse,
    tags=["external_evidence"],
)
def get_product_external_evidence(
    product_id: int,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> ProductExternalEvidenceResponse:
    try:
        return ExternalEvidenceService(db=db, cfg=cfg).get_product_evidence(product_id)
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/api/v1/products/{product_id}/external-evidence",
    response_model=ExternalEvidenceRecord,
    tags=["external_evidence"],
)
def create_product_external_evidence(
    product_id: int,
    payload: ExternalEvidenceCreateRequest,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> ExternalEvidenceRecord:
    try:
        return ExternalEvidenceService(db=db, cfg=cfg).create_evidence(product_id, payload)
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch(
    "/api/v1/external-evidence/{evidence_id}/status",
    response_model=ExternalEvidenceRecord,
    tags=["external_evidence"],
)
def patch_external_evidence_status(
    evidence_id: int,
    payload: ExternalEvidenceStatusPatchRequest,
    db: Database = Depends(get_db),
    cfg: Settings = Depends(get_settings),
) -> ExternalEvidenceRecord:
    try:
        return ExternalEvidenceService(db=db, cfg=cfg).patch_evidence_status(evidence_id, payload)
    except EvidenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EvidenceTransitionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
