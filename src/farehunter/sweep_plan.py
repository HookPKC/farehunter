"""巡檢多久重查一次、先查哪些行程（ADR 0007，2026-12-25）。各家巡檢共用。

**為什麼需要**：原本同一趟一律隔 24 小時重查，四成多的查價花在隔天重查。拿 2026-12-11～24 的資料重播：
上次查到的價格離通知門檻 10% 以內的，重查 335 次換到 22 則通知；貴 10–25% 的，409 次換 3 則；貴 25% 以上的，
460 次一則都沒有。另外看板上「每月最低」的 34 格有 16 格超過 3 天沒更新。

**多久重查**（wait_days，看上次查到什麼）：
- 官網去回加總比上次查的時候便宜 DROP 以上 → 馬上；
- 離通知門檻 NEAR 以內 → WAIT_NEAR 天；官網看得到這趟（官網估價跟查到的差不多）、而且沒降價的，等 WAIT 天就好；
- 貴 10–25% → WAIT 天；貴 25% 以上、或沒有去回都直飛 → WAIT_FAR 天；
- 看板上每月最低的那一趟，最多隔 WAIT 天。
通知門檻＝固定門檻和同期低價（seasonal）取高的那個。

**抓到失敗的頁面**（resting）：驗證頁多半是隨機的，跟查哪一趟無關，所以很快再試；同一家連續失敗越多次隔越久
（每次乘 RETRY_STEP，最多 WAIT_FAR 天）。只看自己這一家：原本「兩家都解析不到就 7 天都不查」，但 ScrapingAnt
八成會失敗，Bright Data 剛好也碰到一次驗證頁就停查一週——2026-12-25 有 21 趟被擋，16 趟是前幾天才查到過價格的。

**先查哪些**（queue）：預估會通知的線索（官網和 Kiwi，換算成 Google 價後在門檻 LIKELY 倍以內，越低的越前面）→
其餘官網最便宜的 → 接近門檻、該重查的 → Google 日曆線索（Picker）→ 看板每月最低 → 快取裡估價在門檻 FAR 倍
以內的（更貴的查了也不會通知：第一次查快取行程 91 次，一則都沒有）。還沒到期的不排；都查完還有額度，就由
gap_fill 去補同期資料最少的日子。

**預估會通知的，八條線一起先輪完**（first）：每小時只查得了約 6 次，混在一起輪的話，線索多的線排很久，線索少的
線卻在查不會通知的日子。但查到也發不出來的不算（2026-12-28 模擬：不跳過的話，優先查幾乎沒有好處）：
- 近期通知過、又沒有再便宜一截的（storage.told_floor）→ 照一般順序重查就好；
- 同期低價當天的名額用完了、或台灣半夜 → 先不查，早上 7 點後再查（Limits.open_now）。現在查到只會白白等到
  下次重查；半夜發的你早上才看到，票有兩成已經不見了，還用掉那條線一整天的名額。
太久沒查到東西的線（QUIET_DAYS），它的第一趟也一起先查。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from . import kiwi_fares, official_fares, seasonal
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS
from .notify import quiet_hours
from .storage import meaningfully_cheaper

DROP = 0.03                  # 官網降這麼多就馬上重查：這種重查有四成 Google 也降 5% 以上，沒降的只有一成
NEAR = 1.10                  # 上次價格 ≤ 通知門檻 × 這個數＝接近門檻
FAR = 1.25                   # 上次價格 > 通知門檻 × 這個數＝太貴，短期內很難降到門檻
LIKELY = 1.05                # 線索換算後 ≤ 通知門檻 × 這個數＝很可能會通知，排最前面（32 趟裡 13 趟真的達標；平常 29 趟 1 趟）
WAIT_NEAR = 1.5              # 隔 1.5–3 天重查換到通知的機率是隔天重查的兩倍；每日摘要看近幾天，也不會漏
WAIT = 3.0
WAIT_FAR = 7.0
LOOK_DAYS = 14               # 更早查的不算查過（同期低價也只看近 14 天）
RETRY_STEP = 4               # 失敗的頁面：第一次隔幾小時由各家自己定，之後每次乘這個數
QUIET_DAYS = 0.75            # 一條線這麼久沒查到東西就保底排一趟（健康檢查規定 36 小時內要有新的實價）
MIN_LEAD_DAYS = 2            # 同 brightdata_flights.MIN_LEAD_DAYS

OFFICIAL, KIWI = "官網", "Kiwi"
NEAR_LIMIT, PICKER, BOARD, CACHE, QUIET = "接近門檻", "Picker", "看板最低", "快取", "保底"


class Limits:
    """每條線、每個出發日現在的通知門檻（固定門檻和同期低價取高的）。同一輪只算一次。"""

    def __init__(self, store, now: datetime, routes: list[dict], legs: dict | None = None):
        """routes：合併過 defaults 的航線設定（config.yaml）；legs：官網單程價（同期樣本不足時用）。"""
        self.store, self.now, self.legs, self._memo, self._trips = store, now, legs or {}, {}, {}
        self.routes = {(r["origin"], r["destination"]): r for r in routes if r.get("absolute_threshold")}

    def ratio(self, o: str, d: str, dep: str, price: float) -> float | None:
        """價格是通知門檻的幾倍；這條線沒設門檻就 None。"""
        route = self.routes.get((o, d))
        if route is None:
            return None
        return price / max(route["absolute_threshold"], self._seasonal(o, d, dep, route) or 0)

    def open_now(self, o: str, d: str, price: float) -> bool:
        """以這個價格，現在查到的話通知發不發得出去：固定門檻附近的隨時都發；同期低價要當天的名額還在、而且不是半夜。"""
        route = self.routes[(o, d)]
        if price <= route["absolute_threshold"] * LIKELY:
            return True
        rule = seasonal.rule_from(route)
        return (rule is not None and not quiet_hours(self.now)
                and seasonal.sent_today(self.store, o, d, self.now) < rule.per_route_daily)

    def _seasonal(self, o: str, d: str, dep: str, route: dict) -> float | None:
        """跟 seasonal.level 算的一樣；一輪要算幾百個出發日，所以每條線的行情只讀一次。"""
        key = (o, d, dep)
        if key not in self._memo:
            level, rule = None, seasonal.rule_from(route)
            if rule:
                if (o, d) not in self._trips:
                    self._trips[(o, d)] = seasonal.recent(self.store, route, self.now, rule, "0000", "9999")
                first, last = seasonal.season(dep, rule)
                level = seasonal.threshold(
                    [p for day, p in self._trips[(o, d)] if first <= day <= last], route["absolute_threshold"], rule,
                    lambda: seasonal.official_season(self.legs, route, dep, self.now, rule))
            self._memo[key] = level.limit if level else None
        return self._memo[key]


class SweepPlan:
    def __init__(self, store, now: datetime, *, limits: Limits | None = None, legs: dict | None = None):
        self.store, self.now, self.limits = store, now, limits
        self.legs = legs or {}                   # 官網單程價（official_fares.estimate 的結果）
        self._looks: dict = {}
        self._lows: dict = {}
        self.why: dict = {}                      # (出發地, 目的地, 去程日, 回程日) → 為什麼排進去
        self.guess: dict = {}                    # 同上 → 線索換算的 Google 價（只有預估會通知的）
        self.first: set = set()                  # 同上：各線一起先輪完的（見模組說明）

    # ---- 查過什麼 ----------------------------------------------------------------

    def looks(self, o: str, d: str) -> dict:
        """這條線近 LOOK_DAYS 天每一趟最近一次查到什麼（storage.trip_looks）。"""
        if (o, d) not in self._looks:
            since = (self.now - timedelta(days=LOOK_DAYS)).isoformat(timespec="seconds")
            self._looks[(o, d)] = self.store.trip_looks(o, d, since)
        return self._looks[(o, d)]

    def forget(self, o: str, d: str) -> None:
        """這條線剛查過東西：下次重新讀（同一輪後面幾家巡檢才看得到）。"""
        self._looks.pop((o, d), None)
        self._lows.pop((o, d), None)

    def official(self, o: str, d: str, dep: str, ret: str) -> float | None:
        """現在官網去回加總的估價；哪一段沒有票價就 None。"""
        return official_fares.total(self.legs, o, d, dep, ret)

    # ---- 多久重查 ----------------------------------------------------------------

    def wait_days(self, o: str, d: str, dep: str, ret: str, look, cached: float | None = None) -> float:
        """上次查過之後要隔幾天再查（見模組說明）。cached：快取現在的估價，比上次查到的便宜就用它判斷。"""
        _, price, then = look
        now = self.official(o, d, dep, ret)
        if now and then and now <= then * (1 - DROP):
            return 0.0
        if price is None:
            return WAIT_FAR
        if self.limits is None:
            return WAIT
        ratio = self.limits.ratio(o, d, dep, min(price, cached or price))
        if ratio is None:
            return WAIT
        # 最便宜的就是官網看得到的那家：一降價就會知道，不用常查。估價比查到的貴很多＝便宜的是別家（樂桃、
        # 酷航之類），它們降價官網看不出來
        watched = now is not None and then is not None and then <= price * official_fares.CAP_SLACK
        wait = WAIT_FAR if ratio > FAR else WAIT if ratio > NEAR or watched else WAIT_NEAR
        return min(wait, WAIT) if (dep, ret) in self.board_lows(o, d) else wait

    def due(self, o: str, d: str, dep: str, ret: str, cached: float | None = None,
            at_most: float = WAIT_FAR) -> bool:
        """這一趟現在該不該查：沒查過，或上次查完已經隔得夠久。at_most：最多隔幾天。"""
        look = self.looks(o, d).get((dep, ret))
        if look is None:
            return True
        age = _julian(self.now) - look[0]
        return age >= min(self.wait_days(o, d, dep, ret, look, cached), at_most)

    def outcome(self, o: str, d: str, dep: str, ret: str) -> str:
        """這一輪剛查完這趟，結果是什麼（寫 log 用）。"""
        look = self.looks(o, d).get((dep, ret))
        if look is None or _julian(self.now) - look[0] > 1e-3:
            return "頁面失敗"
        return "沒有直飛" if look[1] is None else f"{look[1]:,.0f}"

    def resting(self, provider: str, o: str, d: str, dep: str, ret: str, hours: float) -> bool:
        """這一家上次查這趟拿到失敗的頁面，還不到再試的時候。hours：第一次失敗後隔幾小時再試。"""
        failed = self.store.failed_pages(provider, o, d, dep, ret)
        if failed is None:
            return False
        times, at = failed
        return _julian(self.now) - at < min(hours / 24 * RETRY_STEP ** (times - 1), WAIT_FAR)

    # ---- 先查哪些 ----------------------------------------------------------------

    def _known(self, o: str, d: str):
        """還來得及出發、晚數在範圍內、上次有查到價格的行程：[(價格, 去程日, 回程日)]，便宜的在前。"""
        earliest = (self.now.date() + timedelta(days=MIN_LEAD_DAYS)).isoformat()
        return sorted((price, dep, ret) for (dep, ret), (_, price, _) in self.looks(o, d).items()
                      if price is not None and dep >= earliest and MIN_STAY_NIGHTS
                      <= (date.fromisoformat(ret) - date.fromisoformat(dep)).days <= MAX_STAY_NIGHTS)

    def board_lows(self, o: str, d: str) -> list[tuple[str, str]]:
        """每個出發月份查過的最便宜那一趟（看板「每月最低」顯示的就是這些）。"""
        if (o, d) not in self._lows:
            best: dict = {}
            for _, dep, ret in self._known(o, d):
                best.setdefault(dep[:7], (dep, ret))
            self._lows[(o, d)] = [best[m] for m in sorted(best)]
        return self._lows[(o, d)]

    def near_limit(self, o: str, d: str) -> list[tuple[str, str]]:
        """上次價格離通知門檻 NEAR 以內的行程，越接近（或越低於）門檻的越前面。"""
        if self.limits is None:
            return []
        out = []
        for price, dep, ret in self._known(o, d):
            ratio = self.limits.ratio(o, d, dep, price)
            if ratio is not None and ratio <= NEAR:
                out.append((ratio, dep, ret))
        return [(dep, ret) for _, dep, ret in sorted(out)]

    def _likely(self, o: str, d: str, official) -> tuple[list[tuple[str, str, str, float]], set]:
        """預估會通知的線索 → ([(哪一種, 去程日, 回程日, 換算的 Google 價)]，離門檻越近（或越低於）的越前面；
        先不查的 {(去程日, 回程日)})。官網用含稅估價，Kiwi 打 GOOGLE_RATIO 折；Kiwi 同一個出發日只取最便宜的一種回程。"""
        if self.limits is None:
            return [], set()
        found = [(OFFICIAL, dep, ret, self.official(o, d, dep, ret)) for dep, ret in official]
        earliest = (self.now.date() + timedelta(days=MIN_LEAD_DAYS)).isoformat()
        since = (self.now - timedelta(hours=kiwi_fares.STALE_HOURS)).isoformat(timespec="seconds")
        days = set()
        for dep, ret, price in self.store.kiwi_fares(o, d, earliest, since):      # 同一天出發的，便宜的在前
            if dep not in days:
                days.add(dep)
                found.append((KIWI, dep, ret, price * kiwi_fares.GOOGLE_RATIO))
        ranked, later = [], set()
        for why, dep, ret, guess in found:
            sendable = self._sendable(o, d, dep, ret, guess)
            if sendable:
                ranked.append((self.limits.ratio(o, d, dep, guess), dep, ret, why, guess))
            elif sendable is False:
                later.add((dep, ret))
        return [(why, dep, ret, guess) for _, dep, ret, why, guess in sorted(ranked)], later

    def _sendable(self, o: str, d: str, dep: str, ret: str, price: float | None) -> bool | None:
        """預估是 price 的話，現在查到發不發得出通知。False＝要等（Limits.open_now）；
        None＝不會通知：太貴、不知道多少，或近期通知過、沒有再便宜一截。"""
        ratio = None if price is None else self.limits.ratio(o, d, dep, price)
        if ratio is None or ratio > LIKELY:
            return None
        told = self.store.told_floor(o, d, dep, ret)
        if told is not None and not meaningfully_cheaper(price, told):
            return None
        return self.limits.open_now(o, d, price)

    def _board(self, o: str, d: str, cached) -> list[tuple[str, str]]:
        """看板每月最低要顯示的行程：查過的最便宜那一趟；快取裡有更便宜、還沒查過的也查，換成實價。"""
        month = {dep[:7]: self.looks(o, d)[(dep, ret)][1] for dep, ret in self.board_lows(o, d)}
        fresh: dict = {}
        for dep, ret, _, price in cached:
            if (dep, ret) not in self.looks(o, d) and price < month.get(dep[:7], float("inf")):
                fresh.setdefault(dep[:7], (dep, ret))
        return self.board_lows(o, d) + [fresh[m] for m in sorted(fresh)]

    def _worth(self, o: str, d: str, dep: str, price: float) -> bool:
        """快取估價離通知門檻不遠（FAR 倍以內），值得去查實價。沒設門檻的線一律查。"""
        ratio = self.limits and self.limits.ratio(o, d, dep, price)
        return not ratio or ratio <= FAR

    def _quiet(self, o: str, d: str) -> bool:
        """這條線 QUIET_DAYS 沒查到東西了。"""
        looks = self.looks(o, d)
        return not looks or _julian(self.now) - max(at for at, _, _ in looks.values()) >= QUIET_DAYS

    def queue(self, o: str, d: str, cached, *, official=(), picker=()) -> list[tuple[str, str, str | None]]:
        """這條線該查的行程 [(去程日, 回程日, 航空公司)]，先查的在前。還沒到期的不列。

        cached：快取候選 [(去程日, 回程日, 航空公司, 快取價)]，便宜的在前；官網和 Picker 線索是 [(去程日, 回程日)]。
        """
        cached = list(cached)
        info = {(dep, ret): (carriers, price) for dep, ret, carriers, price in reversed(cached)}
        likely, later = self._likely(o, d, official)
        near = self.near_limit(o, d)
        later |= {(dep, ret) for dep, ret in near
                  if self._sendable(o, d, dep, ret, self.looks(o, d)[(dep, ret)][1]) is False}
        out, seen = [], later - {(dep, ret) for _, dep, ret, _ in likely}
        self.guess.update({(o, d, dep, ret): guess for _, dep, ret, guess in likely})
        for why, trips in (*((why, [(dep, ret)]) for why, dep, ret, _ in likely),
                           (OFFICIAL, official), (NEAR_LIMIT, near), (PICKER, picker),
                           (BOARD, self._board(o, d, cached)),
                           (CACHE, [t[:2] for t in cached if self._worth(o, d, t[0], t[3])])):
            for dep, ret in trips:
                carriers, price = info.get((dep, ret), (None, None))
                # Kiwi 說很便宜、Google 上次查卻很貴的：照 Google 的，但最多隔 WAIT 天就再確認一次
                if (dep, ret) in seen or not self.due(o, d, dep, ret, price, WAIT if why == KIWI else WAIT_FAR):
                    continue
                seen.add((dep, ret))
                self.why[(o, d, dep, ret)] = why
                out.append((dep, ret, carriers))
        self.first.update((o, d, dep, ret) for dep, ret, _ in out if (o, d, dep, ret) in self.guess)
        if self._quiet(o, d):
            looks = self.looks(o, d)
            for dep, ret in [] if out else sorted(self.board_lows(o, d) or official,          # 不管到期沒，最久沒查的
                                                  key=lambda t: looks[t][0] if t in looks else 0.0)[:1]:
                self.why[(o, d, dep, ret)] = QUIET
                out.append((dep, ret, info.get((dep, ret), (None, None))[0]))
            self.first.update((o, d, dep, ret) for dep, ret, _ in out[:1])
        return out


def _julian(t: datetime) -> float:
    """跟 SQLite 的 julianday() 同一把尺。"""
    return t.astimezone(timezone.utc).timestamp() / 86400 + 2440587.5
