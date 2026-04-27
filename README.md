# roblox-marketplace-intel

Data pipeline for analyzing the Roblox limited-item marketplace: a live log of
item state and every observed trade, stored in Postgres (Supabase), designed
for price-movement and market-microstructure analysis.

## What this collects

Two independent streams from the Rolimons public API:

1. **`itemdetails`** — the current state of every tracked limited. Polled
   hourly. Captures RAP, Rolimons value, demand score, trend direction,
   and the projected/hyped/rare flags for every item.

2. **`saleactivity`** — actual trades as they happen. Polled every 60s.
   Each row is one sale with `old_rap` and `new_rap`, from which the sale
   price is recoverable via `10 × (new_rap − old_rap) + old_rap`.

The saleactivity stream is the more valuable of the two — it's the tick-by-tick
order flow of the Roblox limiteds market. With a few weeks of it, you can do
real microstructure analysis: price-impact per trade, liquidity by item, RAP
drift vs listed-value divergence, detection of coordinated buy/sell clusters.

## Schema

Five tables, designed around the principle that history is append-only:

| Table            | Type                 | Purpose                                                    |
|------------------|----------------------|------------------------------------------------------------|
| `items`          | Current state (upsert) | One row per item, latest known values                    |
| `item_snapshots` | Append-only          | Full state at each poll — complete time series per item   |
| `price_events`   | Append-only, sparse  | One row per *changed field* per item — cheap to query     |
| `sales`          | Append-only, deduped | One row per observed trade with RAP delta and sale price  |
| `scrape_runs`    | Append-only          | Observability: when each run started, what it wrote, any errors |

Plus two convenience views: `items_rap_divergence` (current RAP vs Rolimons
value, in %) and `sales_24h` (24-hour volume and price range by item).

See [`sql/001_schema.sql`](sql/001_schema.sql) for the full schema.

## Architecture

```
                         ┌─────────────────────┐
                         │    Rolimons API     │
                         └──────────┬──────────┘
                                    │
                    ┌───────────────┴───────────────┐
                    │                               │
             /itemapi/itemdetails        /market/v1/saleactivity
                hourly, 1 req/min         every 60s, polite
                    │                               │
                    ▼                               ▼
              ┌────────────┐                  ┌────────────┐
              │ parse +    │                  │ parse +    │
              │ compute Δ  │                  │ derive     │
              │ vs prev    │                  │ sale price │
              └──────┬─────┘                  └──────┬─────┘
                     │                               │
                     ▼                               ▼
         ┌──────────────────────────────────────────────────┐
         │              Supabase (Postgres)                 │
         │  items · item_snapshots · price_events · sales   │
         │                 scrape_runs                      │
         └──────────────────────────────────────────────────┘
```

## Project layout

```
roblox-marketplace-intel/
├── run.py                   # top-level entrypoint
├── requirements.txt
├── .env.example
├── sql/
│   └── 001_schema.sql       # run this against a fresh Supabase project
├── src/
│   ├── config.py            # env-driven configuration
│   ├── logging_setup.py     # rotating file + console logs
│   ├── rolimons_client.py   # typed API client with retries and 429 backoff
│   ├── database.py          # Supabase writes (batched, change-detection)
│   ├── scrape_itemdetails.py
│   ├── scrape_saleactivity.py
│   └── main.py              # CLI command dispatch
├── scripts/
│   ├── smoke_test.py        # end-to-end validation
│   ├── run_itemdetails.bat  # Windows scheduled task runner
│   └── run_saleactivity.bat
├── logs/
└── data/
```

## Setup

### 1. Supabase project

Create a new free-tier project at [supabase.com/dashboard](https://supabase.com/dashboard).
From **Settings → API**, copy:

- **Project URL** (e.g. `https://xxxxx.supabase.co`)
- **`service_role` key** (not anon — we need to bypass RLS for server-side writes)

Open the **SQL Editor** and paste in the contents of `sql/001_schema.sql`. Run it.
You should see five tables and two views created.

### 2. Python environment

```bash
cd roblox-marketplace-intel
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### 3. Configure

```bash
cp .env.example .env
# Edit .env, fill in SUPABASE_URL and SUPABASE_KEY
```

### 4. Verify

```bash
python scripts/smoke_test.py
```

This does three read-only checks (Rolimons itemdetails, Rolimons saleactivity,
Supabase connection + expected tables). It writes nothing. If all three pass,
you're ready.

### 5. Run

Single-shot (recommended — schedule these):

```bash
python run.py itemdetails    # one itemdetails poll
python run.py saleactivity   # one saleactivity poll
```

Continuous loop (convenient for local dev):

```bash
python run.py loop
```

### 6. Schedule

On Windows, use Task Scheduler with the provided `.bat` files. Setup notes
are in the header comments of each script:

- `scripts/run_itemdetails.bat` — every 1 hour
- `scripts/run_saleactivity.bat` — every 1 minute

On Linux/macOS, use cron:

```cron
# itemdetails, every hour on the hour
0 * * * * cd /path/to/roblox-marketplace-intel && python run.py itemdetails

# saleactivity, every minute
* * * * * cd /path/to/roblox-marketplace-intel && python run.py saleactivity
```

## Design notes

**Why append-only price history with delta tracking, not full snapshots?**
Space efficiency and query efficiency. A snapshot table would grow as
`items × polls`; a delta table grows as `state changes × items that changed`.
Most items don't change between hourly polls, so deltas are much sparser.
We keep `item_snapshots` too (full state at each poll) because some analyses
need "what was the state at time T" and the delta table alone can't answer
that without a reconstruction query. The two tables complement each other.

**Why derive `rap_change` and `est_sale_price` as generated columns?**
So the sale price is always consistent with the RAP delta — no risk of one
being updated without the other. It also means queries don't need to
re-derive the price on every read.

**Why a `sales` unique constraint on `(item_id, sold_at, old_rap, new_rap)`?**
Because saleactivity polls will overlap — if you poll every 60s and the API
returns the last 2 minutes of trades, the same trade will appear multiple
times across runs. The unique constraint lets `upsert(on_conflict=...)`
silently skip duplicates, so you can safely over-poll.

**Why the tight User-Agent + Referer headers?**
Rolimons' API returns 403 without them. The client sets both explicitly
to identify as a browser-like caller — which is what the unofficial
community wrappers recommend.

**Why separate `item_snapshots` and `items`?**
`items` is the "what does this item look like right now" table — indexed,
joined against, small (one row per item). `item_snapshots` is the audit log
— heavy, time-partitioned in effect, optimized for time-range queries.
Putting them in one table would either bloat indexes or lose history.

## What this is for

This is the data backend for a planned analysis piece on price movement and
structure in the Roblox limited-item market. Concrete questions it's designed
to answer:

- How does RAP drift from Rolimons value differ by demand tier?
- What does the distribution of sale-to-sale price impact look like?
- Are there items where sale clusters arrive faster than the general
  background rate, and do those clusters precede price movement?
- How does the recovery curve look after a flagged "projected" event?

The scraper is the foundation. Analysis lives in a companion notebook
(not in this repo).

## API & rate limits

Source: [unofficial Rolimons API docs](https://frames-2.gitbook.io/rolimon-docs/)
and [vexsyx/rolimons-api-docs](https://github.com/vexsyx/rolimons-api-docs).

- `itemdetails` is cached server-side for ~1 minute. Polling more often than
  that returns stale data; we poll hourly as a sufficient cadence for
  state-change detection.
- `saleactivity` is polled every ~3 seconds on Rolimons' own live page.
  We use 60 seconds as a respectful cadence.
- The client retries on 429 with exponential backoff (5s → 10s → 20s → 40s).

## License

MIT. The Rolimons API is a third-party service; this project is not
affiliated with or endorsed by Rolimons. Use responsibly.
