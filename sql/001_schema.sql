-- items: current state, one row per item_id, upserted on every poll
CREATE TABLE IF NOT EXISTS items (
    item_id            BIGINT PRIMARY KEY,
    name               TEXT,
    acronym            TEXT,
    rap                INTEGER,
    rolimons_value     INTEGER,
    default_value      INTEGER,
    demand             SMALLINT,
    trend              SMALLINT,
    projected          BOOLEAN,
    hyped              BOOLEAN,
    rare               BOOLEAN,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_items_name ON items(name);
CREATE INDEX IF NOT EXISTS idx_items_demand ON items(demand);
CREATE INDEX IF NOT EXISTS idx_items_rap ON items(rap);


-- item_snapshots: append-only log of state at each poll
-- One row per (item_id, polled_at)
CREATE TABLE IF NOT EXISTS item_snapshots (
    id             BIGSERIAL PRIMARY KEY,
    item_id        BIGINT NOT NULL,
    polled_at      TIMESTAMPTZ NOT NULL,
    rap            INTEGER,
    rolimons_value INTEGER,
    default_value  INTEGER,
    demand         SMALLINT,
    trend          SMALLINT,
    projected      BOOLEAN,
    hyped          BOOLEAN,
    rare           BOOLEAN
);

CREATE INDEX IF NOT EXISTS idx_item_snapshots_item_time
    ON item_snapshots(item_id, polled_at DESC);
CREATE INDEX IF NOT EXISTS idx_item_snapshots_time
    ON item_snapshots(polled_at DESC);


-- price_events: append-only log of CHANGES only
-- Written only when a field differs from the previous state for that item
CREATE TABLE IF NOT EXISTS price_events (
    id             BIGSERIAL PRIMARY KEY,
    item_id        BIGINT NOT NULL,
    recorded_at    TIMESTAMPTZ NOT NULL,
    field_name     TEXT NOT NULL,   -- 'rap', 'rolimons_value', 'demand', 'trend', etc.
    old_value      NUMERIC,
    new_value      NUMERIC,
    delta_pct      NUMERIC,          -- (new - old) / old * 100, NULL when old is 0 or NULL
    data_source    TEXT NOT NULL DEFAULT 'rolimons_itemdetails'
);

CREATE INDEX IF NOT EXISTS idx_price_events_item_time
    ON price_events(item_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_price_events_field_time
    ON price_events(field_name, recorded_at DESC);


-- sales: append-only log of actual trades from /market/v1/saleactivity
-- This is the key table for microstructure analysis.
-- Each row is one observed trade with RAP before/after.
-- Sale price can be backed out from: sale_price = 10 * (new_rap - old_rap) + old_rap
CREATE TABLE IF NOT EXISTS sales (
    id             BIGSERIAL PRIMARY KEY,
    item_id        BIGINT NOT NULL,
    sold_at        TIMESTAMPTZ NOT NULL,     -- from the API timestamp
    old_rap        INTEGER,
    new_rap        INTEGER,
    rap_change     INTEGER GENERATED ALWAYS AS (new_rap - old_rap) STORED,
    est_sale_price NUMERIC GENERATED ALWAYS AS (10 * (new_rap - old_rap) + old_rap) STORED,
    observed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    raw_payload    JSONB,                      -- keep the raw row just in case
    UNIQUE (item_id, sold_at, old_rap, new_rap)  -- de-dupe natural key
);

CREATE INDEX IF NOT EXISTS idx_sales_item_time ON sales(item_id, sold_at DESC);
CREATE INDEX IF NOT EXISTS idx_sales_time ON sales(sold_at DESC);
CREATE INDEX IF NOT EXISTS idx_sales_rap_change ON sales(rap_change);


-- scrape_runs: track each run of the scraper for observability
CREATE TABLE IF NOT EXISTS scrape_runs (
    id                BIGSERIAL PRIMARY KEY,
    run_type          TEXT NOT NULL,           -- 'itemdetails', 'saleactivity', etc.
    started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at       TIMESTAMPTZ,
    items_seen        INTEGER,
    items_upserted    INTEGER,
    events_recorded   INTEGER,
    sales_recorded    INTEGER,
    success           BOOLEAN NOT NULL DEFAULT FALSE,
    error_message     TEXT,
    duration_ms       INTEGER GENERATED ALWAYS AS (
        EXTRACT(EPOCH FROM (finished_at - started_at)) * 1000
    ) STORED
);

CREATE INDEX IF NOT EXISTS idx_scrape_runs_type_time
    ON scrape_runs(run_type, started_at DESC);


-- Convenience view: most recent snapshot per item
CREATE OR REPLACE VIEW items_latest AS
SELECT DISTINCT ON (item_id)
    item_id, polled_at, rap, rolimons_value, default_value,
    demand, trend, projected, hyped, rare
FROM item_snapshots
ORDER BY item_id, polled_at DESC;


-- Convenience view: RAP divergence (value vs rap, one of the core signals)
CREATE OR REPLACE VIEW items_rap_divergence AS
SELECT
    i.item_id,
    i.name,
    i.rap,
    i.rolimons_value,
    i.demand,
    i.trend,
    CASE
        WHEN i.rolimons_value > 0 THEN
            ROUND(((i.rap::NUMERIC - i.rolimons_value) / i.rolimons_value * 100)::NUMERIC, 2)
        ELSE NULL
    END AS rap_vs_value_pct,
    i.last_updated_at
FROM items i
WHERE i.rap IS NOT NULL AND i.rolimons_value IS NOT NULL
  AND i.rolimons_value > 0;


-- Convenience view: 24h sale volume by item
CREATE OR REPLACE VIEW sales_24h AS
SELECT
    item_id,
    COUNT(*) AS sale_count_24h,
    SUM(est_sale_price) AS volume_robux_24h,
    MIN(est_sale_price) AS min_price_24h,
    MAX(est_sale_price) AS max_price_24h,
    AVG(est_sale_price) AS avg_price_24h,
    MAX(sold_at) AS last_sale_at
FROM sales
WHERE sold_at >= NOW() - INTERVAL '24 hours'
GROUP BY item_id;
