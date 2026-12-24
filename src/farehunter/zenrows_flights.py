"""ZenRows 補同期資料的 Google 實價（ADR 0005、0006，2026-12-25）。

**為什麼有這支**：同期低價要有 10 趟以上「出發日前後兩週、近兩週查到」的價格才能判斷，而其他來源
每天多半在查快取和虎航官網上最便宜的那幾天，二到四月出發的日子查得太少。2026-12-24：未來 120 天
八條線合計 944 個出發日，有 410 個（四成多）湊不滿 10 趟，高雄飛沖繩三、四月各只查過 2 趟。

**做什麼**：每輪最多 1 頁，專挑「同期查過最少」的那段出發日，八條線一起比。網址、解析、寫入都沿用
Bright Data 的，流程沿用 chocodata_flights.ColdSweeper，只換抓取、額度和選日方式。查到的是 Google
直飛實價（source 仍是 'google'），照一般規則寫入、也能觸發巡檢警報。

**怎麼選哪一天**（GapSweeper.next_trip）：
- 每個出發日算同期查過幾趟；先補「差一兩趟就到 10 趟」的段落（馬上就能判斷），再補最缺的；
- 那一段裡補得差不多好的日子（NEAR_BEST）先挑還沒查過的出發日（同一天出發、只換回程的價格都差不多，
  湊滿趟數行情也不準），再挑官網（虎航、捷星）去回加總最便宜的，比較可能查到好價；
- 同一段日期、去回的星期幾都相同的行程最近查過沒有直飛的跳過；近兩週查過的行程不重查（重查不會多一趟）；
- 每一段都有 min_samples 趟之後，再往 2 倍、3 倍補，樣本越多同期判斷越準；3 倍也滿了就不查。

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
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import requests

from . import chocodata_flights as cd
from . import official_fares, seasonal
from .brightdata_flights import MIN_LEAD_DAYS, MISS_MEMORY_DAYS, STAY_NIGHTS, search_url
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS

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

HORIZON_DAYS = 120           # 只補這麼多天內的出發日；更遠的班表和價格都還會大變
#: 補得跟最好的差不多（≥ 這個比例）的日子都算，再從裡面挑官網最便宜的
NEAR_BEST = 0.8
TARGET_STEPS = (1, 2, 3)     # 目標趟數＝min_samples 的幾倍，依序補滿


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


def _counts(deps: list[date], days: list[date], span: int) -> list[int]:
    """每個出發日的同期趟數：deps 裡跟它相差 span 天以內的有幾趟（同一天出發、回程不同的各算一趟）。"""
    first, step = days[0], [0] * (len(days) + 1)
    for d in deps:
        lo, hi = max(0, (d - first).days - span), min(len(days) - 1, (d - first).days + span)
        if lo <= hi:
            step[lo] += 1
            step[hi + 1] -= 1
    out, n = [], 0
    for x in step[:-1]:
        n += x
        out.append(n)
    return out


def _gains(counts: list[int], target: int, span: int) -> list[float]:
    """在每個出發日補一趟的價值：前後 span 天每一天「還缺幾趟」的倒數加總（缺 1 趟算 1、缺 10 趟算 0.1）。
    差一點就夠的段落先補滿，馬上就能拿來判斷；最缺的留到後面，總共要補的趟數不變。"""
    short, total = [1 / (target - n) if n < target else 0 for n in counts], [0]
    for x in short:
        total.append(total[-1] + x)
    return [total[min(len(short), i + span + 1)] - total[max(0, i - span)] for i in range(len(short))]


class GapSweeper(cd.ColdSweeper):
    """補同期資料最少的出發日。查一頁、解析、寫入、記帳都用 ColdSweeper.check。"""
    provider = PROVIDER
    label = "ZenRows"
    checkers = (*cd.ColdSweeper.checkers, PROVIDER)
    usage_fetcher = staticmethod(remaining)

    def __init__(self, store, now: datetime, routes, *, rule: seasonal.Rule | None = None,
                 legs: dict | None = None, **kw):
        self.routes = list(dict.fromkeys(routes))
        self.rule = rule or seasonal.Rule()
        self.legs = legs or {}                   # 官網單程價（official_fares.estimate 的結果）
        super().__init__(store, now, **kw)
        for k in ("hinted", "official_hinted"):  # 這兩個數字是冷門線巡檢的線索，這裡沒有
            self.stats.pop(k, None)
        self.stats["gap_days"] = 0

    def _allowance(self) -> int:
        return allowance(self.store, self.now, self.usage_fetcher())

    def _default_fetch(self):
        return fetch

    def _days(self) -> list[date]:
        today = self.now.date()
        return [today + timedelta(days=i) for i in range(MIN_LEAD_DAYS, HORIZON_DAYS + 1)]

    def _seen_trips(self, o: str, d: str) -> set[tuple[str, str]]:
        """近 lookback_days 天查到直飛實價的不同行程。條件跟 storage.recent_trip_prices 一樣
        （那是同期低價用的行情），有測試鎖住兩邊數出來相同。"""
        rows = self.store.conn.execute(
            """SELECT DISTINCT depart_date, return_date FROM observations
               WHERE origin=? AND destination=? AND source='google' AND fare_class='any' AND stops=0
                 AND return_date IS NOT NULL AND return_date != ''
                 AND julianday(return_date) - julianday(depart_date) BETWEEN ? AND ?
                 AND depart_date >= date(observed_at, '+2 day')
                 AND julianday(observed_at) >= julianday(?) AND julianday(observed_at) <= julianday(?)""",
            (o, d, MIN_STAY_NIGHTS, MAX_STAY_NIGHTS, self._ago(days=self.rule.lookback_days),
             self.now.isoformat(timespec="seconds"))).fetchall()
        return {(r[0], r[1]) for r in rows}

    def _misses(self, o: str, d: str) -> list[tuple[str, str]]:
        """最近查過、沒有去回都直飛的行程（每一家查的都算）。"""
        since = self._ago(days=MISS_MEMORY_DAYS)
        return [(dep, ret) for p in self.checkers
                for dep, ret, _ in self.store.api_miss_trips(p, o, d, since)]

    def _no_return_on(self, day: date, seen: set, misses: list, flies: bool) -> set[int]:
        """這一天出發，回程落在星期幾（0＝週一）會沒有直飛：看同一段日期、同一個星期幾出發的查詢結果。

        沒有直飛可能是去程沒飛、也可能是回程沒飛。那天確定有飛（查到過直飛，或 flies＝官網有班次）
        就只跳過落空過的回程；看不出來時落空一次就整天跳過，免得每種回程都白查一次。"""
        def returns(trips):
            pairs = ((date.fromisoformat(a), date.fromisoformat(b)) for a, b in trips)
            return {b.weekday() for a, b in pairs
                    if a.weekday() == day.weekday() and abs((a - day).days) <= self.rule.window_days}
        found, missed = returns(seen), returns(misses)
        return missed - found if found or flies or not missed else set(range(7))

    def _trip_on(self, o: str, d: str, day: date, seen: set, official: dict,
                 misses: list) -> tuple[str, str] | None:
        """這一天出發、還沒查過的一趟：官網最便宜的回程優先，再來是住 STAY_NIGHTS 晚上下的。"""
        dep, since = day.isoformat(), self._ago(days=MISS_MEMORY_DAYS)
        nights = sorted(range(MIN_STAY_NIGHTS, MAX_STAY_NIGHTS + 1), key=lambda n: (abs(n - STAY_NIGHTS), n))
        rets = [(day + timedelta(days=n)).isoformat() for n in nights]
        skip = self._no_return_on(day, seen, misses, dep in official)
        for ret in dict.fromkeys(([official[dep][1]] if dep in official else []) + rets):
            if date.fromisoformat(ret).weekday() in skip:
                continue
            if (dep, ret) not in seen and not any(
                    self.store.api_checked_since(p, o, d, dep, ret, since) for p in self.checkers):
                return dep, ret
        return None

    def next_trip(self) -> tuple[str, str, str, str] | None:
        """(出發地, 目的地, 去程日, 回程日)。None＝每一段都查得夠多了，不必花點數。"""
        days, span = self._days(), self.rule.window_days
        state = {}
        for o, d in self.routes:
            seen = self._seen_trips(o, d)
            state[(o, d)] = (seen, _counts([date.fromisoformat(a) for a, _ in seen], days, span))
        self.stats["gap_days"] = sum(n < self.rule.min_samples for _, c in state.values() for n in c)
        for step in TARGET_STEPS:
            best = None
            for (o, d), (seen, counts) in state.items():
                gains = _gains(counts, step * self.rule.min_samples, span)
                open_days = [i for i, g in enumerate(gains) if g > 0]
                # 補得最多的先看；真的挑到的那天才確認有沒有飛、有沒有查過，免得每天都查資料庫
                open_days.sort(key=lambda i: -gains[i])
                found = self._best_on_route(o, d, days, gains, open_days, seen)
                if found and (best is None or found[0] > best[0]):
                    best = found
            if best:
                return best[1]
        return None

    def _best_on_route(self, o, d, days, gains, open_days, seen):
        official = {dep: (i, ret) for i, (dep, ret) in enumerate(official_fares.pairs(
            self.legs, o, d, earliest=days[0].isoformat(), limit=len(days) * 10))}
        on_day = Counter(dep for dep, _ in seen)              # 這個出發日已經查過幾趟
        misses = self._misses(o, d)
        while open_days:
            top = gains[open_days[0]]
            tier = [i for i in open_days if gains[i] >= NEAR_BEST * top]
            tier.sort(key=lambda i: (on_day[days[i].isoformat()],
                                     official.get(days[i].isoformat(), (math.inf,))[0], -gains[i], i))
            for i in tier:
                trip = self._trip_on(o, d, days[i], seen, official, misses)
                if trip:
                    return top, (o, d, *trip)
            taken = set(tier)
            open_days = [i for i in open_days if i not in taken]
        return None

    def sweep(self, candidates=None) -> None:
        """candidates 不用（保留同一個介面）：要查哪一天只看資料庫裡缺哪一段。"""
        trip = self.next_trip()                  # 額度用完也算一次 gap_days，log 才看得到缺口有沒有變小
        while trip and self.left > 0 and not self.stats["exhausted"]:
            self.check(*trip)
            trip = self.next_trip() if self.left > 0 else None
