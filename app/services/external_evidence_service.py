from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.config import Settings, settings as default_settings
from app.db.database import Database
from app.schemas.phase2b import (
    ActiveConflictReason,
    DemandEvidenceQuality,
    EvidenceStatus,
    EvidenceTraceability,
    ExternalDemandStatus,
    ExternalEvidenceCreateRequest,
    ExternalEvidenceQuality,
    ExternalEvidenceRecord,
    ExternalEvidenceStatusPatchRequest,
    ExternalMarketAssessment,
    MarketCompetitionStatus,
    MarketValidationStatus,
    ProductExternalEvidenceResponse,
    TrendsContextGroup,
    VerifiedReviewsSummary,
    WatchlistMarketValidationItem,
    WatchlistMarketValidationResponse,
    canonicalize_and_validate_url,
    format_canonical_utc,
    parse_canonical_utc_dt,
)
from app.services.dashboard_service import ProductNotFoundError
from app.services.watchlist_service import WatchlistService


class EvidenceNotFoundError(LookupError):
    """HTTP 404 cuando evidence_id no existe."""


class EvidenceTransitionConflictError(ValueError):
    """HTTP 409 cuando una transición de estado de evidencia está prohibida."""


def _canonical_decimal_str(val: Decimal | None) -> str | None:
    if val is None:
        return None
    norm = val.normalize()
    s = format(norm, "f")
    if "." not in s:
        return f"{s}.00"
    int_part, frac_part = s.split(".", 1)
    if len(frac_part) == 1:
        return f"{int_part}.{frac_part}0"
    return s


class ExternalEvidenceService:
    """Servicio determinista de evidencia externa HITL y validación de mercado (Fase 2B v1.3)."""

    def __init__(self, db: Database, cfg: Settings = default_settings) -> None:
        self.db = db
        self.cfg = cfg

    def get_ttl_hours_map(self) -> dict[str, int]:
        return {
            "MERCADOLIBRE_EC_HITL": self.cfg.external_evidence_ttl_hours_mercadolibre_ec,
            "META_ADS_LIBRARY_HITL": self.cfg.external_evidence_ttl_hours_meta_ads_library,
            "TIKTOK_PUBLIC_HITL": self.cfg.external_evidence_ttl_hours_tiktok_public,
            "GOOGLE_SEARCH_TRENDS_HITL": self.cfg.external_evidence_ttl_hours_google_search_trends,
        }

    def create_evidence(
        self,
        product_id: int,
        req: ExternalEvidenceCreateRequest,
        *,
        now_utc: datetime | None = None,
    ) -> ExternalEvidenceRecord:
        ref_now = now_utc or datetime.now(timezone.utc)
        now_str = format_canonical_utc(ref_now)
        cleaned_url, url_sha256 = canonicalize_and_validate_url(req.source_url, req.source_type)

        obs_dt = parse_canonical_utc_dt(req.observed_at_utc)
        ttl_hours = self.get_ttl_hours_map()[req.source_type]
        exp_dt = obs_dt + timedelta(hours=ttl_hours)
        exp_str = format_canonical_utc(exp_dt)
        price_str = _canonical_decimal_str(req.observed_price_amount)

        # Derivación determinista del estado inicial
        if req.verification_status == "REJECTED_MISMATCH" or req.product_match_confidence == "MISMATCH":
            initial_status: EvidenceStatus = "INVALID_SOURCE"
        elif (
            req.verification_status == "UNVERIFIED"
            or req.product_match_confidence == "MATCH_UNCERTAIN"
            or (req.observation_type == "PUBLISHED_PRICE" and req.observed_currency == "UNKNOWN")
        ):
            initial_status = "UNVERIFIED"
        elif ref_now > exp_dt:
            initial_status = "EXPIRED"
        else:
            initial_status = "OBSERVED"

        admissible_for_supersede = (
            initial_status == "OBSERVED"
            and req.verification_status == "VERIFIED_HITL"
            and req.product_match_confidence in ("MATCH_EXACT", "MATCH_CLOSE")
            and (req.observation_type != "PUBLISHED_PRICE" or req.observed_currency == "USD")
        )

        with self.db.transaction() as conn:
            prod = conn.execute(
                "SELECT product_id FROM products WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            if prod is None:
                raise ProductNotFoundError(f"Producto {product_id} no encontrado.")

            # 1. Deduplicación idempotente exacta
            existing = conn.execute(
                """
                SELECT * FROM external_market_evidence
                WHERE product_id = ?
                  AND source_type = ?
                  AND observation_type = ?
                  AND canonical_url_sha256 = ?
                  AND observed_at_utc = ?
                  AND verification_status = ?
                  AND product_match_confidence = ?
                  AND active_ads_count IS ?
                  AND oldest_ad_start_date_utc IS ?
                  AND observed_price_amount IS ?
                  AND observed_currency IS ?
                  AND price_presentation_comparability IS ?
                  AND observed_listings_count IS ?
                  AND observed_sellers_count IS ?
                  AND public_sales_signal_tier IS ?
                  AND verified_reviews_count IS ?
                  AND search_interest_index IS ?
                  AND trends_region IS ?
                  AND trends_time_window IS ?
                  AND trends_search_type IS ?
                  AND trends_term_match_type IS ?
                  AND trends_normalization_context IS ?
                ORDER BY evidence_id DESC
                LIMIT 1
                """,
                (
                    product_id,
                    req.source_type,
                    req.observation_type,
                    url_sha256,
                    req.observed_at_utc,
                    req.verification_status,
                    req.product_match_confidence,
                    req.active_ads_count,
                    req.oldest_ad_start_date_utc,
                    price_str,
                    req.observed_currency,
                    req.price_presentation_comparability,
                    req.observed_listings_count,
                    req.observed_sellers_count,
                    req.public_sales_signal_tier,
                    req.verified_reviews_count,
                    req.search_interest_index,
                    req.trends_region,
                    req.trends_time_window,
                    req.trends_search_type,
                    req.trends_term_match_type,
                    req.trends_normalization_context,
                ),
            ).fetchone()
            if existing is not None:
                return self._row_to_record(existing, ref_now, is_idempotent_repeat=True)

            # 2. Insertar nueva observación inmutable
            cur = conn.execute(
                """
                INSERT INTO external_market_evidence (
                    product_id, source_type, observation_type, source_url, canonical_url_sha256,
                    observed_at_utc, expires_at_utc, verification_status, evidence_status,
                    product_match_confidence,
                    active_ads_count, oldest_ad_start_date_utc,
                    observed_price_amount, observed_currency, price_presentation_comparability,
                    observed_listings_count, observed_sellers_count,
                    public_sales_signal_tier, verified_reviews_count,
                    search_interest_index, trends_region, trends_time_window,
                    trends_search_type, trends_term_match_type, trends_normalization_context,
                    superseded_by_evidence_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    product_id,
                    req.source_type,
                    req.observation_type,
                    cleaned_url,
                    url_sha256,
                    req.observed_at_utc,
                    exp_str,
                    req.verification_status,
                    initial_status,
                    req.product_match_confidence,
                    req.active_ads_count,
                    req.oldest_ad_start_date_utc,
                    price_str,
                    req.observed_currency,
                    req.price_presentation_comparability,
                    req.observed_listings_count,
                    req.observed_sellers_count,
                    req.public_sales_signal_tier,
                    req.verified_reviews_count,
                    req.search_interest_index,
                    req.trends_region,
                    req.trends_time_window,
                    req.trends_search_type,
                    req.trends_term_match_type,
                    req.trends_normalization_context,
                    now_str,
                ),
            )
            new_id = int(cur.lastrowid)

            # 3. Sustitución atómica segura SOLO si la nueva evidencia es admisible (DAG estricto: evidence_id < new_id)
            if admissible_for_supersede:
                conn.execute(
                    """
                    UPDATE external_market_evidence
                    SET evidence_status = 'SUPERSEDED',
                        superseded_by_evidence_id = ?
                    WHERE product_id = ?
                      AND source_type = ?
                      AND observation_type = ?
                      AND canonical_url_sha256 = ?
                      AND evidence_status = 'OBSERVED'
                      AND evidence_id < ?
                    """,
                    (
                        new_id,
                        product_id,
                        req.source_type,
                        req.observation_type,
                        url_sha256,
                        new_id,
                    ),
                )

            row = conn.execute(
                "SELECT * FROM external_market_evidence WHERE evidence_id = ?",
                (new_id,),
            ).fetchone()
            return self._row_to_record(row, ref_now, is_idempotent_repeat=False)

    def patch_evidence_status(
        self,
        evidence_id: int,
        req: ExternalEvidenceStatusPatchRequest,
        *,
        now_utc: datetime | None = None,
    ) -> ExternalEvidenceRecord:
        ref_now = now_utc or datetime.now(timezone.utc)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM external_market_evidence WHERE evidence_id = ?",
                (evidence_id,),
            ).fetchone()
            if row is None:
                raise EvidenceNotFoundError(f"Evidencia {evidence_id} no encontrada.")

            effective = self._compute_effective_status(row, ref_now)
            if effective in ("INVALID_SOURCE", "SUPERSEDED", "EXPIRED"):
                raise EvidenceTransitionConflictError(
                    f"Evidencia {evidence_id} está en estado terminal '{effective}' y no puede modificarse ni reactivarse."
                )
            if effective == "UNVERIFIED" and req.evidence_status == "UNVERIFIED":
                return self._row_to_record(row, ref_now, is_idempotent_repeat=True)

            new_ver = "UNVERIFIED" if req.evidence_status == "UNVERIFIED" else "REJECTED_MISMATCH"
            conn.execute(
                """
                UPDATE external_market_evidence
                SET evidence_status = ?,
                    verification_status = ?
                WHERE evidence_id = ?
                """,
                (req.evidence_status, new_ver, evidence_id),
            )
            updated = conn.execute(
                "SELECT * FROM external_market_evidence WHERE evidence_id = ?",
                (evidence_id,),
            ).fetchone()
            return self._row_to_record(updated, ref_now, is_idempotent_repeat=False)

    def get_product_evidence(
        self,
        product_id: int,
        *,
        now_utc: datetime | None = None,
    ) -> ProductExternalEvidenceResponse:
        ref_now = now_utc or datetime.now(timezone.utc)
        with self.db.connection() as conn:
            prod = conn.execute(
                "SELECT product_id, name FROM products WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            if prod is None:
                raise ProductNotFoundError(f"Producto {product_id} no encontrado.")
            rows = conn.execute(
                """
                SELECT * FROM external_market_evidence
                WHERE product_id = ?
                ORDER BY evidence_id DESC
                """,
                (product_id,),
            ).fetchall()

        records = [self._row_to_record(r, ref_now) for r in rows]
        assessment = self._evaluate_records(records, ref_now)
        return ProductExternalEvidenceResponse(
            product_id=int(prod["product_id"]),
            product_name=str(prod["name"]),
            assessment=assessment,
            history=records,
        )

    def get_watchlist_market_validation(
        self,
        *,
        now_utc: datetime | None = None,
    ) -> WatchlistMarketValidationResponse:
        ref_now = now_utc or datetime.now(timezone.utc)
        wl = WatchlistService(db=self.db, cfg=self.cfg).list_items(now_utc=ref_now)
        items: list[WatchlistMarketValidationItem] = []

        with self.db.connection() as conn:
            for w in wl.items:
                rows = conn.execute(
                    """
                    SELECT * FROM external_market_evidence
                    WHERE product_id = ?
                    ORDER BY evidence_id DESC
                    """,
                    (w.product_id,),
                ).fetchall()
                records = [self._row_to_record(r, ref_now) for r in rows]
                assessment = self._evaluate_records(records, ref_now)
                items.append(
                    WatchlistMarketValidationItem(
                        product_id=w.product_id,
                        name=w.name,
                        product_type=w.product_type,
                        priority=w.priority,
                        watch_reason=w.watch_reason,
                        gatekeeper_passed=w.gatekeeper_passed,
                        dropi_score_v1=w.dropi_score_v1,
                        projected_sale_price_usd=w.projected_sale_price_usd,
                        supplier_price_usd=w.supplier_price_usd,
                        pre_ad_contribution_usd=w.pre_ad_contribution_usd,
                        external_market_assessment=assessment,
                        research_links=w.research_links,
                    )
                )

        return WatchlistMarketValidationResponse(
            total_watchlist_products=len(items),
            ttl_policy_hours=self.get_ttl_hours_map(),
            price_conflict_ratio_threshold=self.cfg.price_conflict_ratio_threshold,
            items=items,
        )

    def _compute_effective_status(self, row, now_utc: datetime) -> EvidenceStatus:
        stored: EvidenceStatus = row["evidence_status"]
        if stored in ("INVALID_SOURCE", "SUPERSEDED", "EXPIRED"):
            return stored
        exp_dt = parse_canonical_utc_dt(str(row["expires_at_utc"]))
        if now_utc > exp_dt:
            return "EXPIRED"
        return stored

    def _row_to_record(
        self,
        row,
        now_utc: datetime,
        *,
        is_idempotent_repeat: bool = False,
    ) -> ExternalEvidenceRecord:
        effective = self._compute_effective_status(row, now_utc)
        price_val = Decimal(str(row["observed_price_amount"])) if row["observed_price_amount"] is not None else None
        return ExternalEvidenceRecord(
            evidence_id=int(row["evidence_id"]),
            product_id=int(row["product_id"]),
            source_type=row["source_type"],
            observation_type=row["observation_type"],
            source_url=str(row["source_url"]),
            canonical_url_sha256=str(row["canonical_url_sha256"]),
            observed_at_utc=str(row["observed_at_utc"]),
            expires_at_utc=str(row["expires_at_utc"]),
            verification_status=row["verification_status"],
            stored_evidence_status=row["evidence_status"],
            effective_evidence_status=effective,
            product_match_confidence=row["product_match_confidence"],
            active_ads_count=row["active_ads_count"],
            oldest_ad_start_date_utc=row["oldest_ad_start_date_utc"],
            observed_price_amount=price_val,
            observed_currency=row["observed_currency"],
            price_presentation_comparability=row["price_presentation_comparability"],
            observed_listings_count=row["observed_listings_count"],
            observed_sellers_count=row["observed_sellers_count"],
            public_sales_signal_tier=row["public_sales_signal_tier"],
            verified_reviews_count=row["verified_reviews_count"],
            search_interest_index=row["search_interest_index"],
            trends_region=row["trends_region"],
            trends_time_window=row["trends_time_window"],
            trends_search_type=row["trends_search_type"],
            trends_term_match_type=row["trends_term_match_type"],
            trends_normalization_context=row["trends_normalization_context"],
            superseded_by_evidence_id=row["superseded_by_evidence_id"],
            created_at_utc=str(row["created_at_utc"]),
            is_idempotent_repeat=is_idempotent_repeat,
        )

    def _evaluate_records(
        self,
        records: list[ExternalEvidenceRecord],
        now_utc: datetime,
    ) -> ExternalMarketAssessment:
        skew_limit = now_utc + timedelta(seconds=self.cfg.clock_skew_tolerance_seconds)

        # ACTIVE_SET estricto según v1.3
        active_set: list[ExternalEvidenceRecord] = []
        expired_set: list[ExternalEvidenceRecord] = []
        for r in records:
            if r.effective_evidence_status == "EXPIRED":
                expired_set.append(r)
                continue
            if (
                r.effective_evidence_status == "OBSERVED"
                and r.verification_status == "VERIFIED_HITL"
                and r.product_match_confidence in ("MATCH_EXACT", "MATCH_CLOSE")
                and parse_canonical_utc_dt(r.observed_at_utc) <= skew_limit
                and (r.observation_type != "PUBLISHED_PRICE" or r.observed_currency == "USD")
            ):
                active_set.append(r)

        # Trazabilidad por evidencia (incluyendo observaciones válidas con valor 0 o NONE)
        active_ids = sorted(r.evidence_id for r in active_set)
        demand_ids = sorted(
            r.evidence_id
            for r in active_set
            if r.observation_type in ("PUBLIC_TRANSACTION_SIGNAL", "AD_ACTIVITY", "SEARCH_INTEREST_OBSERVATION")
        )
        competition_ids = sorted(r.evidence_id for r in active_set if r.observation_type == "COMPETITION_LISTINGS")
        price_ids = sorted(r.evidence_id for r in active_set if r.observation_type == "PUBLISHED_PRICE")
        reviews_recs = [
            r
            for r in active_set
            if r.observation_type == "PUBLIC_TRANSACTION_SIGNAL" and r.verified_reviews_count is not None
        ]
        reviews_ids = sorted(r.evidence_id for r in reviews_recs)
        trends_recs = [r for r in active_set if r.observation_type == "SEARCH_INTEREST_OBSERVATION"]
        trends_ids = sorted(r.evidence_id for r in trends_recs)

        # 1. Conflictos estrictamente separados (cero contaminación cruzada)
        conflict_reasons: list[ActiveConflictReason] = []
        conflicting_ids: set[int] = set()

        # 1a. price_conflict SOLO sobre COMPARABLE_EXACT + MATCH_EXACT + VERIFIED_HITL + USD
        exact_comparable_prices = [
            r
            for r in active_set
            if r.observation_type == "PUBLISHED_PRICE"
            and r.product_match_confidence == "MATCH_EXACT"
            and r.observed_currency == "USD"
            and r.price_presentation_comparability == "COMPARABLE_EXACT"
            and r.observed_price_amount is not None
        ]
        price_conflict = False
        if len(exact_comparable_prices) >= 2:
            min_p = min(r.observed_price_amount for r in exact_comparable_prices)  # type: ignore[type-var]
            max_p = max(r.observed_price_amount for r in exact_comparable_prices)  # type: ignore[type-var]
            if min_p > Decimal("0") and (max_p / min_p) > self.cfg.price_conflict_ratio_threshold:
                price_conflict = True
                conflict_reasons.append("PRICE_DISPERSION_EXCEEDS_1_50")
                conflicting_ids.update(r.evidence_id for r in exact_comparable_prices)

        # 1b. competition_conflict SOLO sobre COMPETITION_LISTINGS
        comp_recs = [
            r for r in active_set if r.observation_type == "COMPETITION_LISTINGS" and r.observed_listings_count is not None
        ]
        competition_conflict = False
        if len(comp_recs) >= 2:
            has_low = any(r.observed_listings_count <= 5 for r in comp_recs)  # type: ignore[operator]
            has_high = any(r.observed_listings_count > 20 for r in comp_recs)  # type: ignore[operator]
            if has_low and has_high:
                competition_conflict = True
                conflict_reasons.append("COMPETITION_EXTREME_BAND_CONFLICT")
                conflicting_ids.update(r.evidence_id for r in comp_recs)

        # 1c. transaction_signal_conflict SOLO sobre PUBLIC_TRANSACTION_SIGNAL con public_sales_signal_tier + MATCH_EXACT
        exact_sales_tiers = [
            r
            for r in active_set
            if r.observation_type == "PUBLIC_TRANSACTION_SIGNAL"
            and r.product_match_confidence == "MATCH_EXACT"
            and r.public_sales_signal_tier is not None
        ]
        transaction_signal_conflict = False
        if len(exact_sales_tiers) >= 2:
            tiers = {r.public_sales_signal_tier for r in exact_sales_tiers}
            if "NONE" in tiers and "HIGH_OVER_50" in tiers:
                transaction_signal_conflict = True
                conflict_reasons.append("PUBLIC_SALES_TIER_CONFLICT")
                conflicting_ids.update(r.evidence_id for r in exact_sales_tiers)

        # 2. verified_reviews_summary (independiente; NUNCA dispara señal de ventas)
        positive_review_counts = [r.verified_reviews_count for r in reviews_recs if r.verified_reviews_count is not None]
        reviews_summary = VerifiedReviewsSummary(
            has_verified_reviews=any(c > 0 for c in positive_review_counts),
            max_verified_reviews_count=max(positive_review_counts) if positive_review_counts else None,
            reviews_evidence_ids=reviews_ids,
        )

        # 3. external_demand_status (inmune a price_conflict, competition_conflict y verified_reviews_count; cero/NONE NO activa)
        positive_sales_recs = [
            r
            for r in exact_sales_tiers
            if r.public_sales_signal_tier in ("LOW_1_TO_10", "MEDIUM_11_TO_50", "HIGH_OVER_50")
        ]
        positive_ad_or_search_recs = [
            r
            for r in active_set
            if (r.observation_type == "AD_ACTIVITY" and (r.active_ads_count or 0) > 0)
            or (r.observation_type == "SEARCH_INTEREST_OBSERVATION" and (r.search_interest_index or 0) > 0)
        ]
        expired_demand_or_activity = [
            r
            for r in expired_set
            if r.observation_type in ("PUBLIC_TRANSACTION_SIGNAL", "AD_ACTIVITY", "SEARCH_INTEREST_OBSERVATION")
        ]

        if transaction_signal_conflict:
            external_demand_status: ExternalDemandStatus = "CONFLICTING"
        elif positive_sales_recs:
            external_demand_status = "PUBLIC_SIGNAL_OBSERVED"
        elif positive_ad_or_search_recs:
            external_demand_status = "AD_ACTIVITY_ONLY"
        elif not active_set and expired_demand_or_activity:
            external_demand_status = "EXPIRED_ONLY"
        else:
            external_demand_status = "NO_EVIDENCE"

        # 4. market_competition_status (depende EXCLUSIVAMENTE de COMPETITION_LISTINGS y competition_conflict)
        if competition_conflict:
            market_competition_status: MarketCompetitionStatus = "CONFLICTING"
        elif comp_recs:
            max_listings = max(r.observed_listings_count for r in comp_recs)  # type: ignore[type-var]
            if max_listings == 0:
                market_competition_status = "UNKNOWN"
            elif max_listings <= 5:
                market_competition_status = "LOW_OBSERVED"
            elif max_listings <= 20:
                market_competition_status = "MODERATE_OBSERVED"
            else:
                market_competition_status = "HIGH_OBSERVED"
        else:
            market_competition_status = "UNKNOWN"

        # 5. external_evidence_quality (HIGH exige distinct_sources >= 2 Y ALL MATCH_EXACT)
        distinct_sources = len({r.source_type for r in active_set})
        any_conflict = price_conflict or competition_conflict or transaction_signal_conflict
        if not active_set:
            external_evidence_quality: ExternalEvidenceQuality = "NONE"
        elif any_conflict:
            external_evidence_quality = "DEGRADED_CONFLICT"
        elif distinct_sources >= 2 and all(r.product_match_confidence == "MATCH_EXACT" for r in active_set):
            external_evidence_quality = "HIGH"
        elif (len(active_set) >= 2 and any(r.product_match_confidence == "MATCH_EXACT" for r in active_set)) or (
            distinct_sources >= 2
        ):
            external_evidence_quality = "MEDIUM"
        else:
            external_evidence_quality = "LOW"

        # 6. demand_evidence_quality (MULTI_SOURCE_VERIFIED reservado e inalcanzable en v1.3; solo cero/NONE -> NONE)
        if transaction_signal_conflict:
            demand_evidence_quality: DemandEvidenceQuality = "CONFLICTING"
        elif positive_sales_recs:
            tx_sources = len({r.source_type for r in positive_sales_recs})
            demand_evidence_quality = "MULTI_SOURCE_VERIFIED" if tx_sources >= 2 else "SINGLE_SOURCE_VERIFIED"
        elif positive_ad_or_search_recs:
            demand_evidence_quality = "NON_TRANSACTIONAL_ONLY"
        else:
            demand_evidence_quality = "NONE"

        # 7. market_validation_status (usando EXTERNAL_EVIDENCE_OBSERVED según precisión 1.1)
        if any_conflict:
            market_validation_status: MarketValidationStatus = "CONFLICTING_EVIDENCE"
        elif external_demand_status == "PUBLIC_SIGNAL_OBSERVED":
            market_validation_status = "PUBLIC_TRANSACTION_SIGNAL_OBSERVED"
        elif active_set:
            market_validation_status = "EXTERNAL_EVIDENCE_OBSERVED"
        elif expired_set:
            market_validation_status = "EXPIRED_EVIDENCE"
        else:
            market_validation_status = "INSUFFICIENT_EVIDENCE"

        # 8. Grupos de contexto Google Trends (sin agregar contextos distintos)
        grouped_trends: dict[tuple, list[ExternalEvidenceRecord]] = {}
        for r in trends_recs:
            key = (
                r.trends_region,
                r.trends_time_window,
                r.trends_search_type,
                r.trends_term_match_type,
                r.trends_normalization_context,
            )
            grouped_trends.setdefault(key, []).append(r)

        trends_groups: list[TrendsContextGroup] = []
        for key, recs in sorted(grouped_trends.items(), key=lambda kv: str(kv[0])):
            latest = max(recs, key=lambda x: (x.observed_at_utc, x.evidence_id))
            trends_groups.append(
                TrendsContextGroup(
                    trends_region=key[0],
                    trends_time_window=key[1],
                    trends_search_type=key[2],
                    trends_term_match_type=key[3],
                    trends_normalization_context=key[4],
                    latest_index=int(latest.search_interest_index or 0),
                    evidence_ids=sorted(x.evidence_id for x in recs),
                )
            )

        return ExternalMarketAssessment(
            market_validation_status=market_validation_status,
            external_demand_status=external_demand_status,
            market_competition_status=market_competition_status,
            external_evidence_quality=external_evidence_quality,
            demand_evidence_quality=demand_evidence_quality,
            price_conflict=price_conflict,
            competition_conflict=competition_conflict,
            transaction_signal_conflict=transaction_signal_conflict,
            active_conflict_reasons=conflict_reasons,
            verified_reviews_summary=reviews_summary,
            trends_context_groups=trends_groups,
            active_evidence_count=len(active_set),
            expired_evidence_count=len(expired_set),
            distinct_active_sources=distinct_sources,
            evidence_traceability=EvidenceTraceability(
                active_evidence_ids=active_ids,
                demand_evidence_ids=demand_ids,
                competition_evidence_ids=competition_ids,
                price_evidence_ids=price_ids,
                reviews_evidence_ids=reviews_ids,
                trends_evidence_ids=trends_ids,
                conflicting_evidence_ids=sorted(conflicting_ids),
            ),
        )
