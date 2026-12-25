"""挑「同期查過最少」的出發日來補（ADR 0006、0007）。ZenRows 專做這件事，Bright Data 巡檢查完該查的之後也用。

**為什麼需要**：同期低價要有 10 趟以上「出發日前後兩週、近兩週查到」的價格才能判斷，而平常的巡檢多半在查快取
和官網上最便宜的那幾天，二到四月出發的日子查得太少（2026-12-24：未來 120 天八條線合計 944 個出發日，有
410 個湊不滿 10 趟）。

**怎麼選哪一天**（GapPicker.next_trip）：
- 每個出發日算同期查過幾趟；先補「差一兩趟就到 10 趟」的段落（馬上就能判斷），再補最缺的；
- 那一段裡補得差不多好的日子（NEAR_BEST）先挑還沒查過的出發日（同一天出發、只換回程的價格都差不多，
  湊滿趟數行情也不準），再挑官網（虎航、捷星）去回加總最便宜的，比較可能查到好價；
- 同一段日期、去回的星期幾都相同的行程最近查過沒有直飛的跳過；近兩週查過的行程不重查（重查不會多一趟）；
- 每一段都有 min_samples 趟之後，再往 2 倍、3 倍補，樣本越多同期判斷越準；3 倍也滿了就不查。
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timedelta

from . import official_fares, seasonal
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS

HORIZON_DAYS = 120           # 只補這麼多天內的出發日；更遠的班表和價格都還會大變
#: 補得跟最好的差不多（≥ 這個比例）的日子都算，再從裡面挑官網最便宜的
NEAR_BEST = 0.8
TARGET_STEPS = (1, 2, 3)     # 目標趟數＝min_samples 的幾倍，依序補滿
MIN_LEAD_DAYS = 2            # 同 brightdata_flights
MISS_MEMORY_DAYS = 7         # 同 brightdata_flights：最近查過沒有直飛的記這麼久
STAY_NIGHTS = 5
#: 這幾家誰最近拿過這趟的頁面就不再挑
CHECKERS = ("brightdata", "chocodata", "scrapingant", "zenrows")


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


class GapPicker:
    """只挑、不查：要查哪一趟由它決定，抓頁面和寫入由呼叫的那一家做。"""

    def __init__(self, store, now: datetime, routes, *, rule: seasonal.Rule | None = None,
                 legs: dict | None = None):
        self.store, self.now = store, now
        self.routes = list(dict.fromkeys(routes))
        self.rule = rule or seasonal.Rule()
        self.legs = legs or {}                   # 官網單程價（official_fares.estimate 的結果）
        self.gap_days = 0                        # 同期不到 min_samples 趟的出發日數（每次挑都更新）
        self._seen: dict = {}                    # 各線近兩週查過的行程；挑出去的那條線下次重讀
        self._last = None

    def _ago(self, **delta) -> str:
        return (self.now - timedelta(**delta)).isoformat(timespec="seconds")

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
        return [(dep, ret) for p in CHECKERS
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
                 misses: list, tried=frozenset()) -> tuple[str, str] | None:
        """這一天出發、還沒查過的一趟：官網最便宜的回程優先，再來是住 STAY_NIGHTS 晚上下的。"""
        dep, since = day.isoformat(), self._ago(days=MISS_MEMORY_DAYS)
        nights = sorted(range(MIN_STAY_NIGHTS, MAX_STAY_NIGHTS + 1), key=lambda n: (abs(n - STAY_NIGHTS), n))
        rets = [(day + timedelta(days=n)).isoformat() for n in nights]
        skip = self._no_return_on(day, seen, misses, dep in official)
        for ret in dict.fromkeys(([official[dep][1]] if dep in official else []) + rets):
            if date.fromisoformat(ret).weekday() in skip or (o, d, dep, ret) in tried:
                continue
            if (dep, ret) not in seen and not any(
                    self.store.api_checked_since(p, o, d, dep, ret, since) for p in CHECKERS):
                return dep, ret
        return None

    def next_trip(self, skip=frozenset()) -> tuple[str, str, str, str] | None:
        """(出發地, 目的地, 去程日, 回程日)。None＝每一段都查得夠多了，不必再查。skip＝這輪試過的。"""
        days, span = self._days(), self.rule.window_days
        state = {}
        for o, d in self.routes:
            if (o, d) == self._last or (o, d) not in self._seen:
                self._seen[(o, d)] = self._seen_trips(o, d)
            seen = self._seen[(o, d)]
            state[(o, d)] = (seen, _counts([date.fromisoformat(a) for a, _ in seen], days, span))
        self.gap_days = sum(n < self.rule.min_samples for _, c in state.values() for n in c)
        for step in TARGET_STEPS:
            best = None
            for (o, d), (seen, counts) in state.items():
                gains = _gains(counts, step * self.rule.min_samples, span)
                open_days = [i for i, g in enumerate(gains) if g > 0]
                # 補得最多的先看；真的挑到的那天才確認有沒有飛、有沒有查過，免得每天都查資料庫
                open_days.sort(key=lambda i: -gains[i])
                found = self._best_on_route(o, d, days, gains, open_days, seen, skip)
                if found and (best is None or found[0] > best[0]):
                    best = found
            if best:
                self._last = best[1][:2]
                return best[1]
        return None

    def _best_on_route(self, o, d, days, gains, open_days, seen, skip):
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
                trip = self._trip_on(o, d, days[i], seen, official, misses, skip)
                if trip:
                    return top, (o, d, *trip)
            taken = set(tier)
            open_days = [i for i in open_days if i not in taken]
        return None
