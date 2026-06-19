#!/usr/bin/env python3
"""
Build all datasets under data/:

  invezgo_sectoral_daily.csv   — IDX sector index daily OHLCV (Invezgo API)
  invezgo_sectoral_monthly.csv — IDX sector index monthly OHLCV (Invezgo API)
  wti_oil_daily.csv            — WTI crude daily close (Macrotrends)
  wti_oil_monthly.csv          — WTI crude monthly close (Macrotrends)
  returns_daily.csv            — 100 × ln(P_t / P_{t-1}) for WTI + sector indices
  returns_monthly.csv          — same, monthly frequency

Setup:
  cp .env.example .env   # INVEZGO_API_KEY required for sector indices

Usage:
  python scripts/build_data.py
  python scripts/build_data.py --skip-sectors
  python scripts/build_data.py --skip-oil --frequency daily
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from invezgo_client import InvezgoClient, InvezgoError  # noqa: E402

LOG = logging.getLogger("build_data")

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
INVEZGO_CACHE = DATA / "cache" / "invezgo"

SECTORAL_DAILY_OUT = DATA / "invezgo_sectoral_daily.csv"
SECTORAL_MONTHLY_OUT = DATA / "invezgo_sectoral_monthly.csv"
OIL_DAILY_OUT = DATA / "wti_oil_daily.csv"
OIL_MONTHLY_OUT = DATA / "wti_oil_monthly.csv"
RETURNS_DAILY_OUT = DATA / "returns_daily.csv"
RETURNS_MONTHLY_OUT = DATA / "returns_monthly.csv"

MACROTRENDS_PAGE = "https://www.macrotrends.net/2516/wti-crude-oil-prices-10-year-daily-chart"
MACROTRENDS_API = "https://www.macrotrends.net/economic-data/2516/{frequency}"

RESEARCH_SECTORS: dict[str, str] = {
    "energy": "IDXENERGY",
    "basic_materials": "IDXBASIC",
    "industrials": "IDXINDUST",
    "transport_logistics": "IDXTRANS",
    "consumer_cyclicals": "IDXCYCLIC",
    "consumer_noncyclicals": "IDXNONCYC",
    "financials": "IDXFINANCE",
}
CODE_TO_PREFIX = {v: k for k, v in RESEARCH_SECTORS.items()}

# price column → return column (100 × ln(P_t / P_{t-1}))
RETURN_MAP: dict[str, str] = {
    "r_wti": "oil_price",
    "r_energy": "energy",
    "r_basic_materials": "basic_materials",
    "r_industrials": "industrials",
    "r_transport_logistics": "transport_logistics",
    "r_consumer_cyclicals": "consumer_cyclicals",
    "r_consumer_noncyclicals": "consumer_noncyclicals",
    "r_financials": "financials",
}
RETURN_COLS = list(RETURN_MAP.keys())


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--skip-sectors", action="store_true")
    p.add_argument("--skip-oil", action="store_true")
    p.add_argument(
        "--frequency",
        choices=("daily", "monthly", "both"),
        default="both",
        help="Which sector frequency to fetch (default: both daily and monthly)",
    )
    p.add_argument("--start", default=None, help="Start date YYYY-MM-DD")
    p.add_argument("--end", default=None, help="End date YYYY-MM-DD")
    p.add_argument("--pause", type=float, default=None, help="Seconds between Invezgo calls")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args()


def parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def ms_to_date(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def clean_wti_prices(df: pd.DataFrame) -> pd.DataFrame:
    """Non-positive Macrotrends prints (e.g. 0 on 2024-10-25, -36.98 on 2020-04-20) → missing."""
    out = df.copy()
    bad = out["oil_price"] <= 0
    if bad.any():
        bad_dates = out.loc[bad, "date"].astype(str).tolist()
        LOG.warning("Setting %s non-positive WTI price(s) to missing: %s", bad.sum(), bad_dates)
        out.loc[bad, "oil_price"] = pd.NA
    return out


def scaled_log_returns(prices: pd.DataFrame) -> pd.DataFrame:
    """100 × ln(P_t / P_{t-1}) for each mapped price column."""
    df = prices.sort_values("date").copy()
    out = df[["date"]].copy()
    for ret_col, price_col in RETURN_MAP.items():
        if price_col not in df.columns:
            continue
        prev = df[price_col].shift(1)
        out[ret_col] = 100 * np.log(df[price_col] / prev)
    return out


def build_returns_panel(sector_path: Path, oil_path: Path, *, monthly: bool = False) -> pd.DataFrame:
    """Merge sector + WTI levels, compute returns, drop rows with any missing r_*."""
    if not sector_path.exists() or not oil_path.exists():
        LOG.warning("Skipping returns — missing %s or %s", sector_path.name, oil_path.name)
        return pd.DataFrame()

    sectors = pd.read_csv(sector_path, parse_dates=["date"])
    oil = pd.read_csv(oil_path, parse_dates=["date"])

    if monthly:
        # Sector files use month-start; Macrotrends monthly WTI uses month-end.
        sectors = sectors.assign(_period=sectors["date"].dt.to_period("M"))
        oil = oil.assign(_period=oil["date"].dt.to_period("M"))
        levels = sectors.merge(oil[["_period", "oil_price"]], on="_period", how="inner")
        levels = levels.drop(columns=["_period"])
    else:
        levels = sectors.merge(oil[["date", "oil_price"]], on="date", how="inner")

    returns = scaled_log_returns(levels)
    before = len(returns)
    returns = returns.dropna(subset=RETURN_COLS)
    dropped = before - len(returns)
    if dropped:
        LOG.info("Dropped %s return row(s) with missing price on t or t-1", dropped)
    return returns


def write_returns_panels() -> None:
    for freq, sector_path, oil_path, out_path, monthly in (
        ("daily", SECTORAL_DAILY_OUT, OIL_DAILY_OUT, RETURNS_DAILY_OUT, False),
        ("monthly", SECTORAL_MONTHLY_OUT, OIL_MONTHLY_OUT, RETURNS_MONTHLY_OUT, True),
    ):
        panel = build_returns_panel(sector_path, oil_path, monthly=monthly)
        if panel.empty:
            continue
        panel.to_csv(out_path, index=False)
        LOG.info("Wrote %s %s returns -> %s", len(panel), freq, out_path)
def fetch_wti_macrotrends(frequency: str) -> pd.DataFrame:
    """Daily (D) or monthly (M) WTI close from Macrotrends."""
    freq_code = "D" if frequency == "daily" else "M"
    url = MACROTRENDS_API.format(frequency=freq_code)
    LOG.info("Fetching WTI %s from Macrotrends", frequency)
    resp = requests.get(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; Oil-Shock-Interfin/1.0)",
            "Referer": MACROTRENDS_PAGE,
        },
        timeout=120,
    )
    resp.raise_for_status()
    payload = resp.json()
    points = payload.get("data") or []
    if not points:
        raise RuntimeError(f"No WTI data returned for frequency={freq_code}")

    rows = [{"date": ms_to_date(int(ts)), "oil_price": float(price)} for ts, price in points]
    df = pd.DataFrame(rows).drop_duplicates(subset=["date"], keep="last").sort_values("date")
    LOG.info("WTI %s: %s rows (%s .. %s)", frequency, len(df), df["date"].min(), df["date"].max())
    return df


def invezgo_cache_file(code: str, start: date, end: date, frequency: str) -> Path:
    sub = "daily_d" if frequency == "daily" else "monthly"
    return INVEZGO_CACHE / sub / code / f"{start.isoformat()}_{end.isoformat()}.json"


def load_invezgo_cache(code: str, start: date, end: date, frequency: str) -> list[dict] | None:
    """Return cached API points when an on-disk file covers [start, end]."""
    sub = "daily_d" if frequency == "daily" else "monthly"
    cache_dir = INVEZGO_CACHE / sub / code
    if not cache_dir.is_dir():
        return None

    best: tuple[int, Path] | None = None
    for path in cache_dir.glob("*.json"):
        try:
            c_start_s, c_end_s = path.stem.split("_", 1)
            c_start = parse_date(c_start_s)
            c_end = parse_date(c_end_s)
        except ValueError:
            continue
        if c_start <= start and c_end >= end:
            span = (c_end - c_start).days
            if best is None or span > best[0]:
                best = (span, path)

    if best is None:
        return None
    LOG.debug("Cache hit %s", best[1])
    return json.loads(best[1].read_text())


def chart_to_rows(code: str, points: list[dict]) -> pd.DataFrame:
    prefix = CODE_TO_PREFIX.get(code, code.lower())
    rows = []
    for pt in points:
        d = pd.to_datetime(pt.get("date"), errors="coerce")
        if pd.isna(d):
            continue
        rows.append(
            {
                "date": d.date(),
                f"{prefix}": pt.get("close"),
                f"{prefix}_high": pt.get("high"),
                f"{prefix}_low": pt.get("low"),
                f"{prefix}_open": pt.get("open"),
                f"{prefix}_volume": pt.get("volume"),
            }
        )
    return pd.DataFrame(rows)


def fetch_sector_index(
    client: InvezgoClient,
    code: str,
    start: date,
    end: date,
    frequency: str,
) -> pd.DataFrame:
    points = load_invezgo_cache(code, start, end, frequency)
    if points is None:
        LOG.info("Fetching %s %s .. %s (%s)", code, start, end, frequency)
        tf = "M" if frequency == "monthly" else "D"
        points = client.index_chart_multi(code, start, end, timeframe=tf)
        cache = invezgo_cache_file(code, start, end, frequency)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(points, indent=2))

    df = chart_to_rows(code, points)
    if df.empty:
        return df
    return df.drop_duplicates(subset=["date"], keep="last").sort_values("date")


def merge_sector_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    if not frames:
        return pd.DataFrame()
    merged = frames[0]
    for df in frames[1:]:
        merged = merged.merge(df, on="date", how="outer")
    return merged.drop_duplicates(subset=["date"], keep="last").sort_values("date")


def build_sectoral_panel(
    client: InvezgoClient,
    start: date,
    end: date,
    frequency: str,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    codes = list(RESEARCH_SECTORS.values())
    for i, code in enumerate(codes):
        if i > 0 and client.pause_seconds > 0:
            LOG.debug("Pause %.1fs before next index", client.pause_seconds)
        try:
            df = fetch_sector_index(client, code, start, end, frequency)
            if not df.empty:
                frames.append(df)
                unit = "months" if frequency == "monthly" else "days"
                LOG.info("%s: %s %s", code, len(df), unit)
            else:
                LOG.warning("%s: no data returned", code)
        except InvezgoError as exc:
            LOG.error("%s failed: %s", code, exc)

    panel = merge_sector_frames(frames)
    if panel.empty:
        return panel
    return panel[(panel["date"] >= start) & (panel["date"] <= end)]


def sector_date_range(frequency: str, start_arg: str | None, end_arg: str | None) -> tuple[date, date]:
    end = parse_date(end_arg) if end_arg else date.today()
    if start_arg:
        start = parse_date(start_arg)
    elif frequency == "monthly":
        start = date(2000, 1, 1)
    else:
        start = date(2010, 1, 1)
    return start, end


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    DATA.mkdir(parents=True, exist_ok=True)

    if not args.skip_oil:
        for freq, out_path in (("daily", OIL_DAILY_OUT), ("monthly", OIL_MONTHLY_OUT)):
            oil = clean_wti_prices(fetch_wti_macrotrends(freq))
            oil.to_csv(out_path, index=False)
            LOG.info("Wrote %s -> %s", len(oil), out_path)

    if args.skip_sectors:
        write_returns_panels()
        return

    freqs: tuple[str, ...]
    if args.frequency == "both":
        freqs = ("daily", "monthly")
    else:
        freqs = (args.frequency,)

    try:
        client = InvezgoClient.from_env(pause_seconds=args.pause)
    except InvezgoError as exc:
        raise SystemExit(str(exc)) from exc

    for frequency in freqs:
        start, end = sector_date_range(frequency, args.start, args.end)
        panel = build_sectoral_panel(client, start, end, frequency)
        out_path = SECTORAL_MONTHLY_OUT if frequency == "monthly" else SECTORAL_DAILY_OUT
        if panel.empty and out_path.exists() and out_path.stat().st_size > 50:
            LOG.warning("No sector data fetched; keeping existing %s", out_path)
            continue
        panel.to_csv(out_path, index=False)
        LOG.info("Wrote %s rows -> %s", len(panel), out_path)
        if not panel.empty:
            LOG.info("Coverage (%s):\n%s", frequency, panel.notna().sum())

    write_returns_panels()


if __name__ == "__main__":
    main()
