"""Minimal client for Invezgo Indonesia Stock Data API."""

from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime
from typing import Any

import requests

LOG = logging.getLogger("invezgo")

BASE_URL = os.environ.get("INVEZGO_BASE_URL", "https://api.invezgo.com")

# Advance plan: stay conservative to avoid ThrottlerException (429)
DEFAULT_PAUSE = float(os.environ.get("INVEZGO_PAUSE_SECONDS", "1.0"))
DEFAULT_MAX_RETRIES = int(os.environ.get("INVEZGO_MAX_RETRIES", "8"))


class InvezgoError(Exception):
    pass


class InvezgoRateLimitError(InvezgoError):
    """429 after all retries exhausted."""


def _retry_after_seconds(response: requests.Response, attempt: int, base: float) -> float:
    """Honor Retry-After header, else exponential backoff with jitter."""
    raw = response.headers.get("Retry-After")
    if raw:
        try:
            return max(float(raw), base)
        except ValueError:
            try:
                until = parsedate_to_datetime(raw)
                return max((until.timestamp() - time.time()), base)
            except (TypeError, ValueError, OSError):
                pass
    # 2, 4, 8, 16… capped at 120s + small jitter
    wait = min(base * (2**attempt), 120.0)
    return wait + random.uniform(0, 0.25 * wait)


@dataclass
class InvezgoClient:
    api_key: str
    base_url: str = BASE_URL
    timeout: int = 120
    pause_seconds: float = DEFAULT_PAUSE
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_base_seconds: float = 2.0
    _last_request_at: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.api_key:
            raise InvezgoError(
                "Missing API key. Set INVEZGO_API_KEY in the environment or .env file."
            )
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "User-Agent": "Oil-Shock-Interfin/1.0",
            }
        )

    @classmethod
    def from_env(
        cls,
        *,
        pause_seconds: float | None = None,
        max_retries: int | None = None,
    ) -> InvezgoClient:
        key = os.environ.get("INVEZGO_API_KEY", "").strip()
        if not key:
            env_file = os.path.join(
                os.path.dirname(os.path.dirname(__file__)), ".env"
            )
            if os.path.isfile(env_file):
                for line in open(env_file, encoding="utf-8"):
                    line = line.strip()
                    if line.startswith("INVEZGO_API_KEY="):
                        key = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        return cls(
            api_key=key,
            pause_seconds=pause_seconds if pause_seconds is not None else DEFAULT_PAUSE,
            max_retries=max_retries if max_retries is not None else DEFAULT_MAX_RETRIES,
        )

    def _throttle(self) -> None:
        """Minimum gap between requests (helps stay under Advance rate limits)."""
        if self.pause_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.pause_seconds:
            time.sleep(self.pause_seconds - elapsed)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url.rstrip('/')}{path}"
        last_response: requests.Response | None = None

        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                resp = self._session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt >= self.max_retries:
                    raise InvezgoError(f"Network error for {url}: {exc}") from exc
                wait = _retry_after_seconds(
                    requests.Response(), attempt, self.retry_base_seconds
                )
                LOG.warning("Network error, retry in %.1fs (%s)", wait, exc)
                time.sleep(wait)
                continue
            finally:
                self._last_request_at = time.monotonic()

            last_response = resp

            if resp.status_code == 204:
                return []

            if resp.status_code == 429:
                if attempt >= self.max_retries:
                    raise InvezgoRateLimitError(
                        f"Rate limit (429) after {self.max_retries} retries: {url}. "
                        f"{resp.text[:300]}. "
                        "Increase --pause or wait for quota reset."
                    )
                wait = _retry_after_seconds(resp, attempt, self.retry_base_seconds)
                LOG.warning(
                    "Rate limited (429), attempt %s/%s — sleeping %.1fs",
                    attempt + 1,
                    self.max_retries,
                    wait,
                )
                time.sleep(wait)
                continue

            if resp.status_code in (502, 503, 504):
                if attempt >= self.max_retries:
                    raise InvezgoError(f"{resp.status_code} {url}: {resp.text[:500]}")
                wait = _retry_after_seconds(resp, attempt, self.retry_base_seconds)
                LOG.warning("HTTP %s, retry in %.1fs", resp.status_code, wait)
                time.sleep(wait)
                continue

            if not resp.ok:
                raise InvezgoError(f"{resp.status_code} {url}: {resp.text[:500]}")

            return resp.json()

        if last_response is not None:
            raise InvezgoError(f"{last_response.status_code} {url}")
        raise InvezgoError(f"Failed to fetch {url}")

    def list_indices(self, category: str | None = None) -> list[dict]:
        items = self._get("/analysis/list/index")
        if not isinstance(items, list):
            raise InvezgoError("Unexpected index list response")
        if category:
            return [x for x in items if x.get("category") == category]
        return items

    def index_chart(
        self, code: str, start: date, end: date
    ) -> list[dict[str, Any]]:
        """Daily OHLCV for an index (e.g. IDXENERGY). ~3-year lookback on Advance."""
        data = self._get(
            f"/analysis/chart/index/{code}",
            params={"from": start.isoformat(), "to": end.isoformat()},
        )
        if not isinstance(data, list):
            raise InvezgoError(f"Unexpected chart response for {code}")
        return data

    def index_chart_multi(
        self,
        code: str,
        start: date,
        end: date,
        timeframe: str = "M",
    ) -> list[dict[str, Any]]:
        """OHLCV at D/W/M etc. for stocks or indexes.

        For sector indices on Advance, timeframe D reaches back to index inception
        (~2021) without the ~3-year 422 enforced on /analysis/chart/index/.
        """
        data = self._get(
            f"/analysis/chart/multi-time/{code}",
            params={
                "from": start.isoformat(),
                "to": end.isoformat(),
                "timeframe": timeframe,
            },
        )
        if not isinstance(data, list):
            raise InvezgoError(f"Unexpected multi-time response for {code}")
        return data
