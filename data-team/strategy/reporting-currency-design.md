# Reporting currency: native value plus derived USD layer (design, 2026-12-25)

Decision: doc 02, "Reporting currency" (founder, delegated to Dhairya). Supersedes the `non_usd_reporting` hide once the layer serves.
Evidence labels: the CODA unit facts are DATA-INFERRED (fsn.value read-only); the H.10 CSV format is checked against the live download.

## 1. Native currency: where it is derived
- Source of truth is the filing's own unit (fsn.value.uom, the XBRL unit of the anchor facts). `common/reporting_currency.py` derives one ISO code per company
  from the latest annual report's anchors (Assets, Revenues, NetIncomeLoss, StockholdersEquity, ...).
- Corroboration (new): the annual currency stands only if the latest periodic filing of any form (10-Q included) does not contradict it.
  CODA: FY2025 10-K 0001493152-26-004135 tags every monetary fact EUR, yet the same net income 3,645,996 is USD in the FY2024 10-K and all FY2026 10-Qs are USD: a unit error, now not flagged.
- A cell carries its currency as `analytics.cell_display_state.reporting_currency` (0150, char(3), USD for a USD reporter). Code: `attach_non_usd` sets `_native_currency` on every row.
  The writer appends `reporting_currency` after the badge columns and writes it only while the table has the column (`currency_column_present`); a demoted cell keeps its currency.
- Cell values stay as printed. No value in `canonical_fact` is ever converted.

## 2. Raw FX table (0149) `raw.fx_rate_h10`
rate_date, currency (ISO), rate numeric(24,8) as published, quote_basis (`usd_per_ccy` | `ccy_per_usd`, from the series id `RXI$US_` / `RXI_`), series_id, source_url, fetched_at, sha256.
Append-only; unique (rate_date, currency, rate), so a revised rate is a new row and the reader takes the latest fetched_at. ND days are not stored. RLS on, no policies.
Job `collector/fx_h10.py`: ONE request (DDP CSV, package series 60f3..., lastobs=10 so a missed day heals), parse (Decimal), batched insert. No new dependency (httpx, csv).

## 3. Conversion (derived layer): `common/fx_convert.py`, called by the metric/screener layer, never the collector
- instant (balance sheet): rate on period end, else nearest prior day, at most 7 days back, else unavailable with a reason.
- duration (income, cash flow): mean of the quoted daily rates over the period (the Fed's convention), inverted once if quoted per USD; needs 50% of weekdays and rates near both ends, else unavailable with a reason.
- per-share (EPS, DPS) same rule as the period; shares never convert (raises). Money Decimal; the applied rate is rounded once (10 dp) and is the rate in the badge, so every USD value is reproducible from its badge.
- Ratios/growth/margins: native currency only. Price-based ratios (P/E, EV, market cap): USD price with USD-layer financials.

## 4. Display and badge
- Company page: native value with the currency code (reporting_currency); the USD layer is a separate toggle/column with badge
  `converted:EUR→USD@1.0713 (Federal Reserve H.10 2026-12-17)` or `... avg of 251 daily rates 2025-01-01..2025-12-31)`.
- Registration: `converted:` added to `metrics/registry.BADGE_KINDS`; 0150 widens the badge CHECK (rendered from BADGE_KINDS).
- Screener: USD-layer values only for cross-company filters; a filter shows the excluded count where a rate is unavailable.

## 5. Migrations (claimed in doc 53, pending, NOT applied)
- 0149 `raw.fx_rate_h10`. 0150 `cell_display_state.reporting_currency` + badge CHECK `converted`. Both have rollback in the header.

## 6. Rollout (each step gated; the hide stays until step 5)
1. Apply 0149, 0150 (founder typed words). 2. Backfill rates (`fx_h10 --from 2015-01-01`, one request) and start the daily job.
3. Write `reporting_currency` in the display writer; verify native cells (units equal the filing's unit). 4. USD layer in the metric/screener layer; spot-check 10 non-USD cells by hand against H.10.
5. (Flipped 2026-12-25, founder approval, after X219.) Flip `USD_LAYER_SERVES` (the one switch): the `non_usd_reporting` hide ends, supersession noted in doc 02. Proof reads ONE currency per filing: `FilingStructure.currency` (`fsn_db.filing_currency`: USD while the switch is off, else the filing's anchor currency); `find_value`, `uom_matches`, `dims.find_value_dim` and `structure.value(...,"USD")` read that currency, so a proof never mixes units (a USD-tagged EPS in a EUR filing does not prove).
6. Metrics: `metrics/usd_layer.py` converts quarterly/annual/instant inputs of price metrics (`price_metrics._usd_context`, active only when the switch is on and the company is a non-USD reporter); ratios, growth and margins stay native (`basis_of`). The quarter (Q/I) hide follows the same switch.
7. Daily job: `.github/workflows/fx-h10-daily.yml` (variable FX_H10_DAILY=true; manual dispatch with `from=2015-01-01` for the backfill).
