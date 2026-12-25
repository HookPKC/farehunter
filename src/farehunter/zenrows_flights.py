"""ZenRows 補同期資料的 Google 實價（ADR 0005、0006，2026-12-25）。

**為什麼有這支**：同期低價要有 10 趟以上「出發日前後兩週、近兩週查到」的價格才能判斷，而其他來源
每天多半在查快取和虎航官網上最便宜的那幾天，二到四月出發的日子查得太少。2026-12-24：未來 120 天
八條線合計 944 個出發日，有 410 個（四成多）湊不滿 10 趟，高雄飛沖繩三、四月各只查過 2 趟。

**做什麼**：每輪最多 1 頁，專挑「同期查過最少」的那段出發日，八條線一起比。網址、解析、寫入都沿用
Bright Data 的，流程沿用 chocodata_flights.ColdSweeper，只換抓取、額度和選日方式。查到的是 Google
直飛實價（source 仍是 'google'），照一般規則寫入、也能觸發巡檢警報。

**怎麼選哪一天**：見 gap_fill.GapPicker（Bright Data 巡檢查完該查的之後，也用同一套挑）。

**額度**：免費方案每月 5,000 點，週期從註冊日起算（每月 24 日）。抓 google.com 規定要用住宅 IP
（不開回 400 REQS002、不扣點），每頁 10 點。每輪先查剩餘點數（免費），留 RESERVE_CREDITS 緩衝，
剩下的頁數平均分到重置日前（同 ScrapingAnt）。2026-12-24 實測 12 次都拿到頁面、2–5 秒，價格跟
剛查過的 Bright Data／SerpAPI 一致。

**金鑰在網址查詢參數裡**（官方規格）。repo 公開、Actions 紀錄公開：錯誤訊息絕不含網址或連線錯誤
原文，回應內容一律先遮掉金鑰。沒有 ZENROWS_API_KEY 時整支不做任何事；任何失敗都只記 log。
"""
from __future__ import annotations

import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone

import requests

from . import chocodata_flights as cd
from . import gap_fill, seasonal
from .brightdata_flights import search_url

log = logging.getLogger(__name__)

API_URL = "https://api.zenrows.com/v1/"
DETAILS_URL = "https://api.zenrows.com/v1/subscriptions/self/details"
PROVIDER = "zenrows"
#: 住宅 IP 是抓 google.com 的必要條件；出口固定美國，避開歐洲 IP 的 Google 同意頁（ScrapingAnt 的教訓）
PARAMS = {"premium_proxy": "true", "proxy_country": "us"}
CREDITS_PER_PAGE = 10
RESERVE_CREDITS = 500        # 每月 5,000 點留一成給手動探測與誤差
PER_RUN_MAX = 1
FALLBACK_DAILY_MAX = 14      # 查不到剩餘點數時
WINDOW_DAYS = 30
WINDOW_MAX = 450
#: 額度用完：HTTP 402，或錯誤碼 AUTH004（官方錯誤碼表）
EXHAUSTED_CODES = ("AUTH004",)
CONNECT_TIMEOUT_S, READ_TIMEOUT_S = 10, 60
RETRY_WAIT_S = 3             # 斷線（連線類錯誤）等幾秒再試一次；讀取逾時不重試


class ZenRowsError(cd.ChocoDataError):
    pass


class ZenRowsExhausted(ZenRowsError, cd.ChocoDataExhausted):
    """點數用完：本輪不再送。"""


def configured() -> bool:
    return bool(os.environ.get("ZENROWS_API_KEY", "").strip())


def _key() -> str:
    key = os.environ.get("ZENROWS_API_KEY", "").strip()
    if not key:
        raise ZenRowsError("missing ZENROWS_API_KEY")
    return key


def _get(session, params: dict):
    """送出請求；斷線等 RETRY_WAIT_S 秒再試一次。例外原文帶完整網址（含金鑰），只留類型。"""
    for last in (False, True):
        try:
            return (session or requests).get(API_URL, params=params,
                                             timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as exc:
            if last or not isinstance(exc, requests.ConnectionError):
                raise ZenRowsError(f"transport: {type(exc).__name__}") from None
        log.info("ZenRows 斷線，%d 秒後再試一次", RETRY_WAIT_S)
        time.sleep(RETRY_WAIT_S)


def fetch(origin: str, dest: str, depart: str, ret: str,
          session: requests.Session | None = None) -> str:
    """回傳 Google Flights 搜尋頁的 HTML。錯誤訊息不含網址（網址裡有金鑰）。"""
    key = _key()
    r = _get(session, {"apikey": key, "url": search_url(origin, dest, depart, ret), **PARAMS})
    if r.status_code != 200:
        try:
            body = r.json()
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        code = str(body.get("code") or "")
        text = cd._redact(f"HTTP {r.status_code} {code} {body.get('title') or ''}".strip(), key)[:200]
        if r.status_code == 402 or code in EXHAUSTED_CODES:
            raise ZenRowsExhausted(text)
        raise ZenRowsError(text)
    if not r.text:
        raise ZenRowsError("HTTP 200 but empty body")
    return r.text


def remaining(session=None) -> tuple[int, datetime] | None:
    """(剩餘點數, 這期結束時間 UTC)；查不到回 None。查詢不扣點，金鑰放 header。"""
    try:
        r = (session or requests).get(DETAILS_URL, headers={"X-API-Key": _key()},
                                      timeout=(CONNECT_TIMEOUT_S, 30))
        if r.status_code != 200:
            log.warning("ZenRows usage：HTTP %s", r.status_code)
            return None
        d = r.json()
        end = datetime.fromisoformat(str(d["period_ends_at"]).replace("Z", "+00:00"))
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        return int(d["credit_limit"]) - int(d["usage_credits"]), end
    except (requests.RequestException, ValueError, KeyError, TypeError, ZenRowsError) as exc:
        log.warning("ZenRows usage 讀不到：%s", type(exc).__name__)
        return None


def allowance(store, now: datetime, usage=None) -> int:
    """這一輪可以送幾頁。usage＝remaining() 的結果（None 表示查不到，退回固定上限）。"""
    today_used = store.api_usage_since(PROVIDER, now.date().isoformat())
    if usage is None:
        window = store.api_usage_since(
            PROVIDER, (now.date() - timedelta(days=WINDOW_DAYS - 1)).isoformat())
        return max(0, min(PER_RUN_MAX, FALLBACK_DAILY_MAX - today_used, WINDOW_MAX - window))
    credits, end = usage
    pages_left = max(0, (credits - RESERVE_CREDITS) // CREDITS_PER_PAGE)
    days_left = max(1, math.ceil((end - now).total_seconds() / 86400))
    daily = (pages_left + today_used) // days_left       # 今天開始時的剩餘頁數平均分
    return max(0, min(PER_RUN_MAX, daily - today_used, pages_left))


class GapSweeper(cd.ColdSweeper):
    """補同期資料最少的出發日。查一頁、解析、寫入、記帳都用 ColdSweeper.check。"""
    provider = PROVIDER
    label = "ZenRows"
    usage_fetcher = staticmethod(remaining)

    def __init__(self, store, now: datetime, routes, *, rule: seasonal.Rule | None = None,
                 legs: dict | None = None, **kw):
        self.gaps = gap_fill.GapPicker(store, now, routes, rule=rule, legs=legs)
        super().__init__(store, now, **kw)
        for k in ("hinted", "official_hinted"):  # 這兩個數字是冷門線巡檢的線索，這裡沒有
            self.stats.pop(k, None)
        self.stats["gap_days"] = 0

    def _allowance(self) -> int:
        return allowance(self.store, self.now, self.usage_fetcher())

    def _default_fetch(self):
        return fetch

    def sweep(self, candidates=None) -> None:
        """candidates 不用（保留同一個介面）：要查哪一天只看資料庫裡缺哪一段。"""
        trip = self.gaps.next_trip()             # 額度用完也算一次 gap_days，log 才看得到缺口有沒有變小
        while trip and self.left > 0 and not self.stats["exhausted"]:
            self.check(*trip)
            trip = self.gaps.next_trip() if self.left > 0 else None
        self.stats["gap_days"] = self.gaps.gap_days
