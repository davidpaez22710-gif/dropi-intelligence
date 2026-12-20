-- Fase 2A (v4.2) — 4 Tablas Satélite y 7 Triggers Bidireccionales
-- Cero ALTER TABLE sobre las 7 tablas originales de Fase 1.

CREATE TABLE IF NOT EXISTS watchlist_items (
    product_id INTEGER PRIMARY KEY,
    priority TEXT NOT NULL DEFAULT 'MEDIUM'
        CHECK (priority IN ('HIGH', 'MEDIUM', 'LOW')),
    watch_reason TEXT NOT NULL DEFAULT 'MANUAL_REVIEW'
        CHECK (watch_reason IN (
            'MANUAL_REVIEW',
            'GATEKEEPER_APPROVED',
            'HIGH_GROSS_MARGIN_UNKNOWN_SHIPPING',
            'MONITOR_STOCK'
        )),
    target_variant_id INTEGER,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE RESTRICT,
    FOREIGN KEY (target_variant_id) REFERENCES product_variants(variant_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_watchlist_priority_updated
    ON watchlist_items (priority, updated_at_utc DESC);

CREATE TABLE IF NOT EXISTS shipping_quote_variants (
    quote_id INTEGER PRIMARY KEY,
    variant_id INTEGER NOT NULL,
    FOREIGN KEY (quote_id) REFERENCES shipping_quotes(quote_id) ON DELETE RESTRICT,
    FOREIGN KEY (variant_id) REFERENCES product_variants(variant_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_shipping_quote_variants_variant
    ON shipping_quote_variants (variant_id);

CREATE TABLE IF NOT EXISTS snapshot_run_metadata (
    run_id TEXT PRIMARY KEY,
    procedure_version TEXT NOT NULL,
    order_by TEXT,
    order_type TEXT CHECK (order_type IS NULL OR order_type IN ('asc', 'desc')),
    page_size INTEGER CHECK (page_size IS NULL OR (page_size >= 1 AND page_size <= 100)),
    normalized_filters_json TEXT NOT NULL DEFAULT '{}',
    retries_affecting_integrity INTEGER NOT NULL DEFAULT 0 CHECK (retries_affecting_integrity >= 0),
    FOREIGN KEY (run_id) REFERENCES snapshot_runs(run_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS snapshot_run_category_results (
    run_id TEXT NOT NULL,
    category_id INTEGER NOT NULL,
    category_name TEXT NOT NULL,
    pages_requested INTEGER NOT NULL CHECK (pages_requested >= 0),
    pages_succeeded INTEGER NOT NULL CHECK (pages_succeeded >= 0),
    pages_failed INTEGER NOT NULL DEFAULT 0 CHECK (pages_failed >= 0),
    items_received INTEGER NOT NULL DEFAULT 0 CHECK (items_received >= 0),
    errors_count INTEGER NOT NULL DEFAULT 0 CHECK (errors_count >= 0),
    retries_count INTEGER NOT NULL DEFAULT 0 CHECK (retries_count >= 0),
    stop_reason TEXT NOT NULL
        CHECK (stop_reason IN ('EMPTY_PAGE', 'MAX_PAGES_CAP', 'FAILED', 'UNKNOWN')),
    scope_completeness TEXT NOT NULL
        CHECK (scope_completeness IN ('COMPLETE_EMPTY_PAGE', 'PARTIAL_CAP', 'INCOMPLETE_ERROR', 'UNKNOWN')),
    PRIMARY KEY (run_id, category_id),
    CHECK (pages_succeeded + pages_failed = pages_requested),
    FOREIGN KEY (run_id) REFERENCES snapshot_runs(run_id) ON DELETE RESTRICT
);

CREATE TRIGGER IF NOT EXISTS trg_watchlist_validate_variant_insert
BEFORE INSERT ON watchlist_items
WHEN NEW.target_variant_id IS NOT NULL
BEGIN
    SELECT CASE
        WHEN (SELECT product_type FROM products WHERE product_id = NEW.product_id) IS NULL
        THEN RAISE(ABORT, 'WATCHLIST_PRODUCT_NOT_FOUND')
        WHEN (SELECT product_type FROM products WHERE product_id = NEW.product_id) != 'VARIABLE'
        THEN RAISE(ABORT, 'SIMPLE_PRODUCT_CANNOT_PIN_VARIANT')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.target_variant_id) IS NULL
        THEN RAISE(ABORT, 'WATCHLIST_VARIANT_NOT_FOUND')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.target_variant_id) != NEW.product_id
        THEN RAISE(ABORT, 'CROSS_PRODUCT_WATCHLIST_VARIANT_FORBIDDEN')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_watchlist_validate_variant_update
BEFORE UPDATE OF product_id, target_variant_id ON watchlist_items
WHEN NEW.target_variant_id IS NOT NULL
BEGIN
    SELECT CASE
        WHEN (SELECT product_type FROM products WHERE product_id = NEW.product_id) != 'VARIABLE'
        THEN RAISE(ABORT, 'SIMPLE_PRODUCT_CANNOT_PIN_VARIANT')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.target_variant_id) IS NULL
        THEN RAISE(ABORT, 'WATCHLIST_VARIANT_NOT_FOUND')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.target_variant_id) != NEW.product_id
        THEN RAISE(ABORT, 'CROSS_PRODUCT_WATCHLIST_VARIANT_FORBIDDEN')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sqv_validate_insert
BEFORE INSERT ON shipping_quote_variants
BEGIN
    SELECT CASE
        WHEN (SELECT product_id FROM shipping_quotes WHERE quote_id = NEW.quote_id) IS NULL
        THEN RAISE(ABORT, 'SHIPPING_QUOTE_NOT_FOUND')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.variant_id) IS NULL
        THEN RAISE(ABORT, 'PRODUCT_VARIANT_NOT_FOUND')
        WHEN (SELECT product_id FROM shipping_quotes WHERE quote_id = NEW.quote_id)
          != (SELECT product_id FROM product_variants WHERE variant_id = NEW.variant_id)
        THEN RAISE(ABORT, 'CROSS_PRODUCT_VARIANT_ATTRIBUTION_FORBIDDEN')
        WHEN (SELECT p.product_type FROM products p
              JOIN shipping_quotes sq ON sq.product_id = p.product_id
              WHERE sq.quote_id = NEW.quote_id) != 'VARIABLE'
        THEN RAISE(ABORT, 'SIMPLE_PRODUCT_VARIANT_QUOTE_FORBIDDEN')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sqv_validate_update
BEFORE UPDATE OF quote_id, variant_id ON shipping_quote_variants
BEGIN
    SELECT CASE
        WHEN (SELECT product_id FROM shipping_quotes WHERE quote_id = NEW.quote_id) IS NULL
        THEN RAISE(ABORT, 'SHIPPING_QUOTE_NOT_FOUND')
        WHEN (SELECT product_id FROM product_variants WHERE variant_id = NEW.variant_id) IS NULL
        THEN RAISE(ABORT, 'PRODUCT_VARIANT_NOT_FOUND')
        WHEN (SELECT product_id FROM shipping_quotes WHERE quote_id = NEW.quote_id)
          != (SELECT product_id FROM product_variants WHERE variant_id = NEW.variant_id)
        THEN RAISE(ABORT, 'CROSS_PRODUCT_VARIANT_ATTRIBUTION_FORBIDDEN')
        WHEN (SELECT p.product_type FROM products p
              JOIN shipping_quotes sq ON sq.product_id = p.product_id
              WHERE sq.quote_id = NEW.quote_id) != 'VARIABLE'
        THEN RAISE(ABORT, 'SIMPLE_PRODUCT_VARIANT_QUOTE_FORBIDDEN')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_products_protect_satellite_update
BEFORE UPDATE OF product_id, product_type ON products
WHEN NEW.product_id IS NOT OLD.product_id OR NEW.product_type IS NOT OLD.product_type
BEGIN
    SELECT CASE
        WHEN NEW.product_id IS NOT OLD.product_id
             AND EXISTS (SELECT 1 FROM watchlist_items WHERE product_id = OLD.product_id)
        THEN RAISE(ABORT, 'CANNOT_CHANGE_PRODUCT_ID_REFERENCED_IN_WATCHLIST')
        WHEN NEW.product_id IS NOT OLD.product_id
             AND EXISTS (
                 SELECT 1 FROM shipping_quote_variants sqv
                 JOIN shipping_quotes sq ON sq.quote_id = sqv.quote_id
                 WHERE sq.product_id = OLD.product_id
             )
        THEN RAISE(ABORT, 'CANNOT_CHANGE_PRODUCT_ID_WITH_VARIANT_QUOTES')
        WHEN NEW.product_type != 'VARIABLE'
             AND EXISTS (
                 SELECT 1 FROM watchlist_items
                 WHERE product_id = OLD.product_id AND target_variant_id IS NOT NULL
             )
        THEN RAISE(ABORT, 'CANNOT_CHANGE_PRODUCT_TYPE_WITH_PINNED_WATCHLIST_VARIANT')
        WHEN NEW.product_type != 'VARIABLE'
             AND EXISTS (
                 SELECT 1 FROM shipping_quote_variants sqv
                 JOIN shipping_quotes sq ON sq.quote_id = sqv.quote_id
                 WHERE sq.product_id = OLD.product_id
             )
        THEN RAISE(ABORT, 'CANNOT_CHANGE_PRODUCT_TYPE_WITH_VARIANT_QUOTES')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_product_variants_protect_satellite_update
BEFORE UPDATE OF product_id ON product_variants
WHEN NEW.product_id IS NOT OLD.product_id
BEGIN
    SELECT CASE
        WHEN EXISTS (SELECT 1 FROM watchlist_items WHERE target_variant_id = OLD.variant_id)
        THEN RAISE(ABORT, 'CANNOT_REASSIGN_VARIANT_PINNED_IN_WATCHLIST')
        WHEN EXISTS (SELECT 1 FROM shipping_quote_variants WHERE variant_id = OLD.variant_id)
        THEN RAISE(ABORT, 'CANNOT_REASSIGN_VARIANT_WITH_ATTRIBUTED_QUOTES')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_shipping_quotes_protect_sqv_update
BEFORE UPDATE OF product_id ON shipping_quotes
WHEN NEW.product_id IS NOT OLD.product_id
BEGIN
    SELECT CASE
        WHEN EXISTS (SELECT 1 FROM shipping_quote_variants WHERE quote_id = OLD.quote_id)
        THEN RAISE(ABORT, 'CANNOT_CHANGE_QUOTE_PRODUCT_ID_WITH_VARIANT_ATTRIBUTION')
    END;
END;
