"""Travelpayouts / Aviasales Data API client.

Endpoint: GET https://api.travelpayouts.com/aviasales/v3/prices_for_dates
Auth: token in X-Access-Token header (env var TRAVELPAYOUTS_TOKEN).
Data comes from the Aviasales search cache (recent user searches), so it's a
"cheapest seen" feed rather than a live availability quote — ideal for price
monitoring, but always verify before booking.

Docs: https://support.travelpayouts.com/hc/en-us/articles/203956163
"""
from __future__ import annotations

import os
import time
import logging
from typing import Optional

import requests

from .models import Offer, stay_ok

# Full-service carriers (vs LCC) relevant to TW/JP/Asia routes
FULL_SERVICE = {"CI","BR","JX","JL","NH","CX","OZ","KE","TG","SQ","MF","VN","PR",
                "MU","CZ","CA","HX","KL","EK","QR","TK","BA","AF","LH","UA","DL","AA"}

log = logging.getLogger(__name__)

BASE_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
AVIASALES_WEB = "https://www.aviasales.com"

#: TravelpayoutsError.status_code 的特殊值：沒有拿到可用的 HTTP 回應
#: （逾時、斷線、200 但本體不是 JSON）。runner 據此熔斷，見 MAX_TRANSPORT_ERRORS。
TRANSPORT_ERROR = 0


class TravelpayoutsError(RuntimeError):
    def __init__(self, status_code: int, body: str):
        super().__init__(f"Travelpayouts API error {status_code}: {body[:500]}")
        self.status_code = status_code
        self.body = body


class TravelpayoutsClient:
    def __init__(self, token: Optional[str] = None,
                 session: Optional[requests.Session] = None):
        self.token = token or os.environ.get("TRAVELPAYOUTS_TOKEN", "")
        self.session = session or requests.Session()

    def search_month(self, origin: str, destination: str, month: str,
                     currency: str = "twd", market: Optional[str] = None,
                     direct: bool = False, one_way: bool = False,
                     limit: int = 1000, max_retries: int = 3) -> dict:
        """Fetch cached cheapest fares for a route in a month (YYYY-MM)."""
        if not self.token:
            raise RuntimeError("Missing TRAVELPAYOUTS_TOKEN environment variable.")
        params = {
            "origin": origin,
            "destination": destination,
            "departure_at": month,          # YYYY-MM => all days in month
            "one_way": "true" if one_way else "false",
            "direct": "true" if direct else "false",
            "unique": "false",
            "sorting": "price",
            "currency": currency,
            "cy": currency,                  # docs use both names across endpoints
            "limit": limit,
            "page": 1,
        }
        if market:
            params["market"] = market
        headers = {"X-Access-Token": self.token,
                   "Accept-Encoding": "gzip, deflate"}

        for attempt in range(1, max_retries + 1):
            # 連線層例外必須轉成 TravelpayoutsError：runner 只接這個、照月份跳過。
            # 2026-10-18 一次 ReadTimeout 原樣拋出，整輪 run() 中止，那一小時
            # 所有航線的觀測連同 commit、心跳全部丟失。不重試——只少一個月份，
            # 下一小時就補回來。
            try:
                resp = self.session.get(BASE_URL, params=params,
                                        headers=headers, timeout=60)
                payload = resp.json() if resp.status_code == 200 else None
            except requests.RequestException as exc:
                raise TravelpayoutsError(
                    TRANSPORT_ERROR, f"{type(exc).__name__}: {exc}") from exc
            if resp.status_code == 200:
                if not payload.get("success", False):
                    raise TravelpayoutsError(200, str(payload.get("error")))
                return payload
            if resp.status_code == 429:
                wait = 2 ** attempt
                log.warning("Rate limited by Travelpayouts, sleeping %ss", wait)
                time.sleep(wait)
                continue
            raise TravelpayoutsError(resp.status_code, resp.text.replace(self.token, "***"))
        raise TravelpayoutsError(429, "Exceeded retry budget (rate limited)")


# ---- parsing (pure function, unit-testable without network) ----------------
def parse_offers(payload: dict, origin: str, destination: str,
                 currency: str = "TWD", max_stops: int | None = None) -> list[Offer]:
    """Flatten a prices_for_dates response; keep the cheapest fare per
    departure date — preferring trips whose stay is within the notify range
    (models.MIN_STAY_NIGHTS–MAX_STAY_NIGHTS): a cheaper 30-night trip must not hide
    a usable 5-night one. Out-of-range trips are kept only when nothing else exists
    for that date, so the price history has no holes.

    Route identity (origin/destination) is stamped from the caller's config,
    NOT from the response: the API returns city codes (e.g. TYO) while config
    uses airport codes (e.g. NRT), and mixing them breaks history matching."""
    best: dict[tuple, Offer] = {}   # (depart_date, fare_class) -> cheapest offer
    for item in payload.get("data", []):
        try:
            if max_stops is not None and int(item.get("transfers", 0) or 0) > max_stops:
                continue
            price = float(item["price"])
            depart_date = str(item["departure_at"])[:10]
            return_date = str(item["return_at"])[:10] if item.get("return_at") else None
            link = item.get("link") or ""
            offer = Offer(
                origin=origin, destination=destination,
                depart_date=depart_date, return_date=return_date,
                price=price,
                currency=str(payload.get("currency", currency)).upper(),
                carriers=item.get("airline", "") or "",
                stops=int(item.get("transfers", 0) or 0),
                duration=str(item.get("duration", "") or ""),
                link=(AVIASALES_WEB + link) if link.startswith("/") else link,
                provider="travelpayouts",
            )
            classes = ["any"]
            if offer.carriers in FULL_SERVICE:
                classes.append("full")
            for fc in classes:
                key = (depart_date, fc)
                prev = best.get(key)
                rank = (not stay_ok(depart_date, return_date), offer.price)
                if prev is None or rank < (not stay_ok(prev.depart_date, prev.return_date),
                                           prev.price):
                    from dataclasses import replace
                    best[key] = replace(offer, fare_class=fc)
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("Skipping malformed offer: %s", exc)
    return [best[k] for k in sorted(best)]
