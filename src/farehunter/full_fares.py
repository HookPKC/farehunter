"""傳統航空特價（華航、長榮、星宇、國泰…）：什麼時候算便宜到值得通知（ADR 0006 文末，2026-12-28 使用者要的
「一般的航空，但是有便宜的」）。

**為什麼重寫**：原本要「比這條線近 14 天最低價再便宜 5%」，等於破新低才響，12/10 打開後 18 天一則都沒有。
價格不用另外查：每次查 Google，頁面上本來就有傳統航空的價格（fare_class='full'）。

**都成立才通知**：
- 比同一段出發日傳統航空的平常價（中位數）便宜一截、而且是最便宜的一成：跟廉航的同期低價用同一組參數
  （seasonal.Rule：12% 以上、10%、前後 14 天出發、至少 10 趟），只是跟傳統航空自己比；
- 最多比廉航同期平常價貴 OVER_LCC：傳統航空最便宜的票多半含一件託運行李，廉航不含；
- 同一條線、差不多時間出發的，REPEAT_DAYS 天內說過就不再說，除非再便宜 REPEAT_PCT%：最低票價常常好幾週都有
  （高雄飛沖繩 8,500 左右），每個出發日各發一則的話 28 天會響 14 次。通知會列同價位的其他日期。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import seasonal
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS
from .other_dates import LIMIT, SAME, OtherDate
from .storage import meaningfully_cheaper
from .travelpayouts import FULL_SERVICE

REASON = "full_drop"
OVER_LCC = 3000              # 廉航加買來回 20 公斤行李約 1,500–1,900（2023–2025 年的報導，現在可能更貴）
REPEAT_DAYS, REPEAT_PCT = 14, 5.0
LOOK_DAYS = 3                # 通知附的其他日期：這幾天內查到的才列（傳統航空隔天再查八成沒變，三天內七成）


@dataclass(frozen=True)
class Deal:
    usual: float             # 傳統航空同期平常價（中位數）
    lcc: float               # 廉航同期平常價
    lcc_estimated: bool      # 廉航那個是官網估價，不是 Google 查到的
    window_days: int

    def detail(self, price: float, currency: str) -> str:
        """通知「觸發」那一行。"""
        lcc = f"約 {round(self.lcc, -2):,.0f}" if self.lcc_estimated else f"{self.lcc:,.0f}"
        gap = price - self.lcc
        than = f"比廉航平常價 {lcc} 貴 {round(gap, -2):,.0f}" if gap >= 50 else f"不比廉航平常價 {lcc} 貴"
        return (f"傳統航空特價：{price:,.0f} {currency}，比前後 {self.window_days} 天出發的傳統航空平常價 "
                f"{self.usual:,.0f} 便宜 {(1 - price / self.usual) * 100:.0f}%，{than}（廉航多半不含託運行李）")


def _rule(route: dict) -> seasonal.Rule:
    return seasonal.rule_from(route) or seasonal.Rule()


def judge(store, route: dict, dep: str, price: float, seen_at: datetime, legs: dict | None = None) -> Deal | None:
    """這個傳統航空直飛價夠不夠便宜；不夠、或資料太少看不出來 → None。只用 seen_at 之前查到的當行情。
    廉航的平常價用 Google 查過的，不夠多就用官網（legs，虎航、捷星）每一種去回組合的估價。"""
    rule = _rule(route)
    span = seasonal.season(dep, rule)
    full = [p for _, p in seasonal.recent(store, route, seen_at, rule, *span, fare_class="full")]
    if len(full) < rule.min_samples:
        return None
    limit, usual = seasonal.cheap_line(full, rule.quantile, rule.below_median)
    if price > limit:
        return None
    lcc = [p for _, p in seasonal.recent(store, route, seen_at, rule, *span, skip=tuple(sorted(FULL_SERVICE)))]
    estimated = len(lcc) < rule.min_samples
    if estimated:
        lcc = seasonal.official_season(legs or {}, route, dep, seen_at, rule)
        if len(lcc) < rule.official_min:
            return None
    middle = sorted(lcc)[len(lcc) // 2]
    return Deal(usual, middle, estimated, rule.window_days) if price <= middle + OVER_LCC else None


def told(store, route: dict, dep: str, price: float) -> bool:
    """這條線差不多時間出發的，最近已經通知過、而且這次沒有再便宜一截。"""
    floor = store.season_alert_floor(route["origin"], route["destination"], REASON,
                                     *seasonal.season(dep, _rule(route)), REPEAT_DAYS)
    return floor is not None and not meaningfully_cheaper(price, floor, REPEAT_PCT)


def others(store, now: datetime, origin: str, dest: str, depart: str, price: float) -> list[OtherDate]:
    """同一條線、同價位的其他傳統航空日期，便宜的在前，每個出發日只列一個。"""
    best: dict = {}
    for dep, ret, p in store.latest_trips(
            origin, dest, (now.date() + timedelta(days=2)).isoformat(), "9999-12-31",
            (now - timedelta(days=LOOK_DAYS)).isoformat(timespec="seconds"),
            (now + timedelta(seconds=1)).isoformat(timespec="seconds"),
            MIN_STAY_NIGHTS, MAX_STAY_NIGHTS, fare_class="full"):
        if dep != depart and p <= price * SAME and (dep not in best or p < best[dep].price):
            best[dep] = OtherDate(dep, ret, p, False)
    return sorted(best.values(), key=lambda x: (round(x.price, -2), x.depart))[:LIMIT]
