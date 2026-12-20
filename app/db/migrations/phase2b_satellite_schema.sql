-- Fase 2B (v1.3) — Tabla Satélite de Evidencia Externa HITL y 4 Triggers de Integridad
-- Cero ALTER TABLE sobre las 11 tablas existentes (Fase 1 + Fase 2A).

CREATE TABLE IF NOT EXISTS external_market_evidence (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN (
        'MERCADOLIBRE_EC_HITL',
        'META_ADS_LIBRARY_HITL',
        'TIKTOK_PUBLIC_HITL',
        'GOOGLE_SEARCH_TRENDS_HITL'
    )),
    observation_type TEXT NOT NULL CHECK (observation_type IN (
        'AD_ACTIVITY',
        'PUBLISHED_PRICE',
        'COMPETITION_LISTINGS',
        'PUBLIC_TRANSACTION_SIGNAL',
        'SEARCH_INTEREST_OBSERVATION'
    )),
    source_url TEXT NOT NULL CHECK (
        length(source_url) BETWEEN 12 AND 500
        AND source_url LIKE 'https://%'
        AND source_url NOT LIKE '%@%'
    ),
    canonical_url_sha256 TEXT NOT NULL CHECK (
        length(canonical_url_sha256) = 64
        AND canonical_url_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    observed_at_utc TEXT NOT NULL CHECK (
        observed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
    ),
    expires_at_utc TEXT NOT NULL CHECK (
        expires_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
    ),
    verification_status TEXT NOT NULL CHECK (verification_status IN (
        'VERIFIED_HITL',
        'UNVERIFIED',
        'REJECTED_MISMATCH',
        'INVALID_URL'
    )),
    evidence_status TEXT NOT NULL CHECK (evidence_status IN (
        'OBSERVED',
        'EXPIRED',
        'UNVERIFIED',
        'INVALID_SOURCE',
        'SUPERSEDED'
    )),
    product_match_confidence TEXT NOT NULL CHECK (product_match_confidence IN (
        'MATCH_EXACT',
        'MATCH_CLOSE',
        'MATCH_UNCERTAIN',
        'MISMATCH'
    )),
    -- AD_ACTIVITY
    active_ads_count INTEGER CHECK (active_ads_count IS NULL OR active_ads_count >= 0),
    oldest_ad_start_date_utc TEXT CHECK (
        oldest_ad_start_date_utc IS NULL
        OR oldest_ad_start_date_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
    ),
    -- PUBLISHED_PRICE (GLOB decimal estricto)
    observed_price_amount TEXT CHECK (
        observed_price_amount IS NULL OR (
            length(observed_price_amount) BETWEEN 1 AND 18
            AND observed_price_amount NOT GLOB '*[^0-9.]*'
            AND observed_price_amount NOT GLOB '*.*.*'
            AND observed_price_amount NOT GLOB '.*'
            AND observed_price_amount NOT GLOB '*.'
            AND CAST(observed_price_amount AS REAL) > 0
        )
    ),
    observed_currency TEXT CHECK (
        observed_currency IS NULL OR observed_currency IN ('USD', 'UNKNOWN')
    ),
    price_presentation_comparability TEXT CHECK (
        price_presentation_comparability IS NULL OR price_presentation_comparability IN (
            'COMPARABLE_EXACT',
            'COMPARABLE_WITH_DIFFERENCES',
            'NOT_COMPARABLE',
            'COMPARABILITY_UNKNOWN'
        )
    ),
    -- COMPETITION_LISTINGS
    observed_listings_count INTEGER CHECK (observed_listings_count IS NULL OR observed_listings_count >= 0),
    observed_sellers_count INTEGER CHECK (observed_sellers_count IS NULL OR observed_sellers_count >= 0),
    -- PUBLIC_TRANSACTION_SIGNAL (señal pública de ventas separada de reseñas verificadas)
    public_sales_signal_tier TEXT CHECK (
        public_sales_signal_tier IS NULL
        OR public_sales_signal_tier IN ('NONE', 'LOW_1_TO_10', 'MEDIUM_11_TO_50', 'HIGH_OVER_50')
    ),
    verified_reviews_count INTEGER CHECK (verified_reviews_count IS NULL OR verified_reviews_count >= 0),
    -- SEARCH_INTEREST_OBSERVATION (Google Trends con contexto obligatorio)
    search_interest_index INTEGER CHECK (
        search_interest_index IS NULL OR (search_interest_index >= 0 AND search_interest_index <= 100)
    ),
    trends_region TEXT CHECK (
        trends_region IS NULL OR trends_region IN ('EC', 'EC-P', 'EC-G', 'EC-A', 'EC-M', 'EC-OTHER')
    ),
    trends_time_window TEXT CHECK (
        trends_time_window IS NULL OR trends_time_window IN ('LAST_7_DAYS', 'LAST_30_DAYS', 'LAST_90_DAYS', 'LAST_12_MONTHS')
    ),
    trends_search_type TEXT CHECK (
        trends_search_type IS NULL OR trends_search_type IN ('WEB_SEARCH', 'YOUTUBE_SEARCH', 'GOOGLE_SHOPPING')
    ),
    trends_term_match_type TEXT CHECK (
        trends_term_match_type IS NULL OR trends_term_match_type IN ('EXACT_PRODUCT_NAME', 'GENERIC_CATEGORY_TERM', 'BRAND_MODEL_TERM')
    ),
    trends_normalization_context TEXT CHECK (
        trends_normalization_context IS NULL OR trends_normalization_context IN ('SINGLE_TERM_STANDALONE', 'MULTI_TERM_COMPARISON')
    ),
    superseded_by_evidence_id INTEGER,
    created_at_utc TEXT NOT NULL CHECK (
        created_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
    ),

    -- 1. Anti-ciclo DAG estricto y coherencia de SUPERSEDED
    CHECK (superseded_by_evidence_id IS NULL OR superseded_by_evidence_id > evidence_id),
    CHECK (
        (evidence_status = 'SUPERSEDED' AND superseded_by_evidence_id IS NOT NULL)
        OR (evidence_status != 'SUPERSEDED' AND superseded_by_evidence_id IS NULL)
    ),

    -- 2. Correspondencia estricta source_type <-> observation_type
    CHECK (
        (observation_type = 'PUBLIC_TRANSACTION_SIGNAL' AND source_type = 'MERCADOLIBRE_EC_HITL')
        OR (observation_type = 'PUBLISHED_PRICE' AND source_type = 'MERCADOLIBRE_EC_HITL')
        OR (observation_type = 'COMPETITION_LISTINGS' AND source_type = 'MERCADOLIBRE_EC_HITL')
        OR (observation_type = 'AD_ACTIVITY' AND source_type IN ('META_ADS_LIBRARY_HITL', 'TIKTOK_PUBLIC_HITL'))
        OR (observation_type = 'SEARCH_INTEREST_OBSERVATION' AND source_type = 'GOOGLE_SEARCH_TRENDS_HITL')
    ),

    -- 3. Paridad condicional 1-a-1 en las cinco ramas
    CHECK (
        (
            observation_type = 'AD_ACTIVITY'
            AND active_ads_count IS NOT NULL
            AND observed_price_amount IS NULL AND observed_currency IS NULL AND price_presentation_comparability IS NULL
            AND observed_listings_count IS NULL AND observed_sellers_count IS NULL
            AND public_sales_signal_tier IS NULL AND verified_reviews_count IS NULL
            AND search_interest_index IS NULL AND trends_region IS NULL AND trends_time_window IS NULL
            AND trends_search_type IS NULL AND trends_term_match_type IS NULL AND trends_normalization_context IS NULL
        )
        OR (
            observation_type = 'PUBLISHED_PRICE'
            AND observed_price_amount IS NOT NULL AND observed_currency IS NOT NULL AND price_presentation_comparability IS NOT NULL
            AND active_ads_count IS NULL AND oldest_ad_start_date_utc IS NULL
            AND observed_listings_count IS NULL AND observed_sellers_count IS NULL
            AND public_sales_signal_tier IS NULL AND verified_reviews_count IS NULL
            AND search_interest_index IS NULL AND trends_region IS NULL AND trends_time_window IS NULL
            AND trends_search_type IS NULL AND trends_term_match_type IS NULL AND trends_normalization_context IS NULL
        )
        OR (
            observation_type = 'COMPETITION_LISTINGS'
            AND observed_listings_count IS NOT NULL
            AND active_ads_count IS NULL AND oldest_ad_start_date_utc IS NULL
            AND observed_price_amount IS NULL AND observed_currency IS NULL AND price_presentation_comparability IS NULL
            AND public_sales_signal_tier IS NULL AND verified_reviews_count IS NULL
            AND search_interest_index IS NULL AND trends_region IS NULL AND trends_time_window IS NULL
            AND trends_search_type IS NULL AND trends_term_match_type IS NULL AND trends_normalization_context IS NULL
        )
        OR (
            observation_type = 'PUBLIC_TRANSACTION_SIGNAL'
            AND (public_sales_signal_tier IS NOT NULL OR verified_reviews_count IS NOT NULL)
            AND active_ads_count IS NULL AND oldest_ad_start_date_utc IS NULL
            AND observed_price_amount IS NULL AND observed_currency IS NULL AND price_presentation_comparability IS NULL
            AND observed_listings_count IS NULL AND observed_sellers_count IS NULL
            AND search_interest_index IS NULL AND trends_region IS NULL AND trends_time_window IS NULL
            AND trends_search_type IS NULL AND trends_term_match_type IS NULL AND trends_normalization_context IS NULL
        )
        OR (
            observation_type = 'SEARCH_INTEREST_OBSERVATION'
            AND search_interest_index IS NOT NULL
            AND trends_region IS NOT NULL AND trends_time_window IS NOT NULL AND trends_search_type IS NOT NULL
            AND trends_term_match_type IS NOT NULL AND trends_normalization_context IS NOT NULL
            AND active_ads_count IS NULL AND oldest_ad_start_date_utc IS NULL
            AND observed_price_amount IS NULL AND observed_currency IS NULL AND price_presentation_comparability IS NULL
            AND observed_listings_count IS NULL AND observed_sellers_count IS NULL
            AND public_sales_signal_tier IS NULL AND verified_reviews_count IS NULL
        )
    ),

    -- 4. Coherencia mínima de estado OBSERVED
    CHECK (
        (evidence_status = 'OBSERVED' AND verification_status = 'VERIFIED_HITL'
         AND product_match_confidence IN ('MATCH_EXACT', 'MATCH_CLOSE')
         AND (observation_type != 'PUBLISHED_PRICE' OR observed_currency = 'USD'))
        OR (evidence_status != 'OBSERVED')
    ),

    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE RESTRICT,
    FOREIGN KEY (superseded_by_evidence_id) REFERENCES external_market_evidence(evidence_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_eme_product_status
    ON external_market_evidence (product_id, evidence_status, observed_at_utc DESC);

CREATE INDEX IF NOT EXISTS idx_eme_dedup_lookup
    ON external_market_evidence (product_id, source_type, observation_type, canonical_url_sha256);

CREATE TRIGGER IF NOT EXISTS trg_eme_validate_insert
BEFORE INSERT ON external_market_evidence
BEGIN
    SELECT CASE
        WHEN NEW.expires_at_utc <= NEW.observed_at_utc
        THEN RAISE(ABORT, 'EVIDENCE_EXPIRY_MUST_EXCEED_OBSERVED_AT')
        WHEN NEW.oldest_ad_start_date_utc IS NOT NULL
             AND NEW.oldest_ad_start_date_utc > NEW.observed_at_utc
        THEN RAISE(ABORT, 'OLDEST_AD_DATE_CANNOT_EXCEED_OBSERVED_AT')
        WHEN (SELECT 1 FROM products WHERE product_id = NEW.product_id) IS NULL
        THEN RAISE(ABORT, 'EVIDENCE_PRODUCT_NOT_FOUND')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_eme_protect_immutability_and_transitions
BEFORE UPDATE ON external_market_evidence
BEGIN
    SELECT CASE
        WHEN NEW.evidence_id IS NOT OLD.evidence_id
          OR NEW.product_id IS NOT OLD.product_id
          OR NEW.source_type IS NOT OLD.source_type
          OR NEW.observation_type IS NOT OLD.observation_type
          OR NEW.source_url IS NOT OLD.source_url
          OR NEW.canonical_url_sha256 IS NOT OLD.canonical_url_sha256
          OR NEW.observed_at_utc IS NOT OLD.observed_at_utc
          OR NEW.expires_at_utc IS NOT OLD.expires_at_utc
          OR NEW.product_match_confidence IS NOT OLD.product_match_confidence
          OR NEW.active_ads_count IS NOT OLD.active_ads_count
          OR NEW.oldest_ad_start_date_utc IS NOT OLD.oldest_ad_start_date_utc
          OR NEW.observed_price_amount IS NOT OLD.observed_price_amount
          OR NEW.observed_currency IS NOT OLD.observed_currency
          OR NEW.price_presentation_comparability IS NOT OLD.price_presentation_comparability
          OR NEW.observed_listings_count IS NOT OLD.observed_listings_count
          OR NEW.observed_sellers_count IS NOT OLD.observed_sellers_count
          OR NEW.public_sales_signal_tier IS NOT OLD.public_sales_signal_tier
          OR NEW.verified_reviews_count IS NOT OLD.verified_reviews_count
          OR NEW.search_interest_index IS NOT OLD.search_interest_index
          OR NEW.trends_region IS NOT OLD.trends_region
          OR NEW.trends_time_window IS NOT OLD.trends_time_window
          OR NEW.trends_search_type IS NOT OLD.trends_search_type
          OR NEW.trends_term_match_type IS NOT OLD.trends_term_match_type
          OR NEW.trends_normalization_context IS NOT OLD.trends_normalization_context
          OR NEW.created_at_utc IS NOT OLD.created_at_utc
        THEN RAISE(ABORT, 'EXTERNAL_EVIDENCE_FIELDS_ARE_IMMUTABLE')

        WHEN OLD.superseded_by_evidence_id IS NOT NULL
             AND NEW.superseded_by_evidence_id IS NOT OLD.superseded_by_evidence_id
        THEN RAISE(ABORT, 'SUPERSEDED_REFERENCE_IS_IMMUTABLE')

        WHEN OLD.evidence_status IN ('INVALID_SOURCE', 'SUPERSEDED', 'EXPIRED')
             AND (NEW.evidence_status IS NOT OLD.evidence_status OR NEW.verification_status IS NOT OLD.verification_status)
        THEN RAISE(ABORT, 'TERMINAL_EVIDENCE_STATUS_CANNOT_TRANSITION')

        WHEN OLD.evidence_status = 'UNVERIFIED' AND NEW.evidence_status = 'OBSERVED'
        THEN RAISE(ABORT, 'UNVERIFIED_CANNOT_REACTIVATE_TO_OBSERVED')

        WHEN NEW.evidence_status = 'SUPERSEDED' AND (
            OLD.evidence_status != 'OBSERVED'
            OR NEW.superseded_by_evidence_id IS NULL
            OR NEW.superseded_by_evidence_id <= OLD.evidence_id
            OR (SELECT product_id FROM external_market_evidence WHERE evidence_id = NEW.superseded_by_evidence_id) != OLD.product_id
            OR (SELECT evidence_status FROM external_market_evidence WHERE evidence_id = NEW.superseded_by_evidence_id) != 'OBSERVED'
            OR (SELECT verification_status FROM external_market_evidence WHERE evidence_id = NEW.superseded_by_evidence_id) != 'VERIFIED_HITL'
        )
        THEN RAISE(ABORT, 'INVALID_SUPERSEDE_TARGET_OR_CYCLE')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_eme_forbid_delete
BEFORE DELETE ON external_market_evidence
BEGIN
    SELECT RAISE(ABORT, 'EXTERNAL_EVIDENCE_DELETE_FORBIDDEN');
END;

CREATE TRIGGER IF NOT EXISTS trg_products_protect_eme_update
BEFORE UPDATE OF product_id ON products
WHEN NEW.product_id IS NOT OLD.product_id
BEGIN
    SELECT CASE
        WHEN EXISTS (SELECT 1 FROM external_market_evidence WHERE product_id = OLD.product_id)
        THEN RAISE(ABORT, 'CANNOT_CHANGE_PRODUCT_ID_WITH_EXTERNAL_EVIDENCE')
    END;
END;
