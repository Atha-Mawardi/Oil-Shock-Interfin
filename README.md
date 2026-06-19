# Oil-Shock-International Finance Final Assignment

Daily IDX **sector index** data via [Invezgo API](https://api.invezgo.com/documentation) (paid BEI data feed).

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env and set INVEZGO_API_KEY (from https://invezgo.com/id/setting/api)
```

**Do not commit `.env` or paste API keys into chat.** If a key was exposed, regenerate it in Invezgo settings.

## Build datasets

```bash
python scripts/build_data.py
```

Writes:

| File | Source |
|------|--------|
| `data/invezgo_sectoral_daily.csv` | Invezgo — seven IDX sector indices, daily OHLCV |
| `data/invezgo_sectoral_monthly.csv` | Invezgo — same indices, monthly OHLCV |
| `data/wti_oil_daily.csv` | [Macrotrends WTI](https://www.macrotrends.net/2516/wti-crude-oil-prices-10-year-daily-chart) — daily close (USD/bbl) |
| `data/wti_oil_monthly.csv` | Macrotrends — monthly close |
| `data/returns_daily.csv` | 100 × ln(P_t / P_{t−1}) for WTI and seven sector indices (daily) |
| `data/returns_monthly.csv` | Same, monthly |

Sector columns per index: `{sector}`, `{sector}_high`, `{sector}_low`, `{sector}_open`, `{sector}_volume`.

Oil columns: `date`, `oil_price`. Return columns: `date`, `r_wti`, `r_energy`, `r_basic_materials`, `r_industrials`, `r_transport_logistics`, `r_consumer_cyclicals`, `r_consumer_noncyclicals`, `r_financials`.

Partial runs:

```bash
python scripts/build_data.py --skip-oil          # sector indices only
python scripts/build_data.py --skip-sectors    # WTI oil only
python scripts/build_data.py --frequency daily # one sector frequency
```

## Analysis notebook

Open `Analysis.ipynb` for the empirical workflow:

1. **QVAR connectedness** (main) — static tables at τ = 0.05 / 0.50 / 0.95, rolling TCI/NET, TCI / TO / FROM / NET / NPDC
2. **Oil beta & quantile regressions** (supporting) — directional gain/loss classification

Exports figures and tables to `output/`. Requires `statsmodels`, `matplotlib`, `seaborn` (see `requirements.txt`).

## API reference

- Base URL: `https://api.invezgo.com`
- Auth: `Authorization: Bearer <JWT>`
- Index chart: `GET /analysis/chart/index/{code}?from=&to=`
- OpenAPI copy: `docs/invezgo-openapi.json`

## Rate limits (Advance)

The scraper paces requests and retries **429** automatically. See [docs/invezgo_limits.md](docs/invezgo_limits.md).

```bash
# Slower if you hit ThrottlerException
python scripts/build_data.py --pause 2.0
```

Monthly mode uses **one API call per index** (not per year) to stay under quota.

## Notes

- **Daily** (`/analysis/chart/index/…`): Advance plan enforces **~3-year** lookback (HTTP 422 before that).
- **Monthly** (`/analysis/chart/multi-time/…?timeframe=M`): **not** blocked back to 2010, but IDX **sector** indices only have bars from about **2021** (earlier years are empty).
- **WTI crude** comes from Macrotrends (`scripts/build_data.py --skip-sectors` to refresh oil only).
- **WTI cleaning:** non-positive prices (e.g. `0` on 2024-10-25, `-36.98` on 2020-04-20) are set to missing before saving. Return rows with any missing price on *t* or *t*−1 are dropped (including 2024-10-25 and 2024-10-28 for `r_wti`). The 2020 negative print is outside the sector sample (2021+), but the same rule applies if you extend the panel backward.
- **Returns:** `r_* = 100 × ln(P_t / P_{t−1})` on inner-joined sector + WTI trading dates.
