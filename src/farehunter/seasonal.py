"""同期低價：跟著出發日期走的警報門檻（ADR 0006，2026-12-23）。

**為什麼需要**：固定門檻是用某一段時間的實價定的，換季就過期。2026-11 的門檻照 12 月出發的
價格定，到 12 月下旬剩下的多是 1–4 月出發的班次，好價常常只比門檻高幾百元，12/19 起一則門檻類
警報都沒有；同時收到的全是春節前後、1 萬 2 以上的「大跌」。

**怎麼判斷**：拿「出發日前後 window_days 天、近 lookback_days 天查到的各趟最新 Google 直飛實價」
當同期行情，三個條件都要成立：
- 在同期最便宜的 quantile（一成）以內——同期裡真的算低；
- 不超過同期中位數 × below_median（便宜 12% 以上）——整段日期都是同一個價時，最便宜一成就是
  平常價（實例：TPE-NRT 8 月底整段 7,909），不算好價；
- 不超過固定門檻 × max_ratio——春節、連假時「同期最便宜」的絕對價格仍然很高，不要發
  （使用者：不用特別找連假，越便宜越好）。
固定門檻仍然有效：低於它照舊通知；這裡只補「高於固定門檻、但以同期來說便宜」的那一段。

**Google 查過的不到 min_samples 趟時**（2026-12-27，約四分之一的出發日）：改拿官網（虎航、捷星）每天票價湊出來的
每一種去回組合當同期行情，標準更嚴——最便宜的 official_quantile 以內、便宜 25% 以上。樣本夠的日子不用官網：
那是「隨便挑一天」的平常價，比我們專挑便宜日子查到的高很多，換過去通知會多七成，多半是天天都有的價格。

runner._sweep_alerts 拿它發通知，sweep_plan 拿它決定哪幾趟接近門檻、該常查。比的是 Google 直飛實價，不是快取價。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta, timezone

from . import official_fares
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS
from .notify import TW

log = logging.getLogger(__name__)

#: 警報理由名稱。跟 absolute／big_drop 共用去重桶（同一趟、同出發日不會因為換個理由再吵一次）。
REASON = "seasonal"


@dataclass(frozen=True)
class Rule:
    quantile: float = 0.10       # 同期各趟最新價裡最便宜的這個比例
    below_median: float = 0.88   # 價格 ≤ 同期中位數 × 這個比例
    max_ratio: float = 1.25      # 價格 ≤ 固定門檻 × 這個比例
    window_days: int = 14        # 出發日前後幾天算「同期」
    lookback_days: int = 14      # 用最近幾天查到的價格
    min_samples: int = 10        # 同期不到這麼多趟就不判斷
    per_route_daily: int = 1     # 每條線每天（台灣日期）最多幾則同期低價
    official_min: int = 15               # 官網湊不到這麼多種去回組合就不判斷（住 3–7 晚：每天飛的線約 145 種、
                                         # 福岡和名古屋約 28 種；15 種時未來 115 天八條線有 99% 判斷得了）
    official_quantile: float = 0.05      # 用官網當行情時：最便宜的這個比例
    official_below_median: float = 0.75  # 用官網當行情時：價格 ≤ 中位數 × 這個比例


@dataclass(frozen=True)
class Threshold:
    limit: float                 # 價格 ≤ limit 才算同期低價
    median: float
    samples: int
    official: bool = False       # 行情是官網估價（median 也是估的），不是 Google 查到的


def rule_from(route_cfg: dict) -> Rule | None:
    """讀 config 的 seasonal 區塊（defaults 或單一航線）。沒寫或 false ＝不用。"""
    raw = route_cfg.get("seasonal")
    if not raw:
        return None
    if raw is True:
        return Rule()
    known = {f.name for f in fields(Rule)}
    unknown = sorted(set(raw) - known)
    if unknown:
        # 不拋錯：_sweep_alerts 外面包著 try，拋了會連固定門檻的警報一起停掉。
        # config.yaml 的鍵另有測試把關（test_config_thresholds）。
        log.error("config 的 seasonal 有不認得的設定，已忽略：%s", "、".join(unknown))
    return Rule(**{k: v for k, v in raw.items() if k in known})


def sent_today(store, o: str, d: str, now: datetime) -> int:
    """這條線今天（台灣日期）已經發過幾則同期低價，對照 Rule.per_route_daily。"""
    midnight = now.astimezone(TW).replace(hour=0, minute=0, second=0, microsecond=0)
    return store.alerts_by_reason_since(o, d, REASON,
                                        midnight.astimezone(timezone.utc).isoformat(timespec="seconds"))


def cheap_line(prices: list[float], quantile: float, below: float) -> tuple[float, float]:
    """(這些價格裡，多少以下算便宜, 中位數)：最便宜的 quantile 以內，而且不超過中位數 × below。"""
    n, ordered = len(prices), sorted(prices)
    median = ordered[n // 2]
    return min(ordered[max(0, int(quantile * n) - 1)], median * below), median


def _strictest(prices: list[float], base: float, rule: Rule, quantile: float, below: float,
               official: bool) -> Threshold | None:
    cheap, median = cheap_line(prices, quantile, below)
    limit = min(base * rule.max_ratio, cheap)
    return Threshold(limit, median, len(prices), official) if limit > base else None


def threshold(prices: list[float], base: float, rule: Rule, official=lambda: ()) -> Threshold | None:
    """prices＝同期各趟最新的 Google 實價（storage.recent_trips）；base＝該線固定門檻；official＝prices 不夠時
    才會呼叫，回傳同期每一種去回組合的官網估價。

    回 None：樣本不足，或算出來沒有比固定門檻高（那一段固定門檻已經會通知）。
    """
    if len(prices) >= rule.min_samples:
        return _strictest(prices, base, rule, rule.quantile, rule.below_median, False)
    guess = official()
    if len(guess) < rule.official_min:
        return None
    return _strictest(guess, base, rule, rule.official_quantile, rule.official_below_median, True)


def season(dep: str, rule: Rule) -> tuple[str, str]:
    """出發日 dep 的「同期」：前後 window_days 天（含頭尾）。"""
    day, window = date.fromisoformat(dep), timedelta(days=rule.window_days)
    return (day - window).isoformat(), (day + window).isoformat()


def recent(store, route: dict, seen_at: datetime, rule: Rule, first: str, last: str, **which) -> list[tuple[str, float]]:
    """seen_at 之前 lookback_days 天查到、出發日在 [first, last] 的各趟最新實價 [(出發日, 價格)]。
    which：只看哪一種票（storage.latest_trips 的 fare_class、skip）。"""
    return store.recent_trips(
        route["origin"], route["destination"], first, last,
        (seen_at - timedelta(days=rule.lookback_days)).isoformat(timespec="seconds"),
        seen_at.isoformat(timespec="seconds"), MIN_STAY_NIGHTS, MAX_STAY_NIGHTS, **which)


def official_season(legs: dict, route: dict, dep: str, seen_at: datetime, rule: Rule) -> list[float]:
    """出發日 dep 同期每一種去回組合的官網估價。太近的出發日不算（跟 recent 一樣，至少 2 天後）。"""
    first, last = season(dep, rule)
    earliest = (seen_at.date() + timedelta(days=official_fares.MIN_LEAD_DAYS)).isoformat()
    return official_fares.totals(legs, route["origin"], route["destination"], max(first, earliest), last)


def level(store, route: dict, dep: str, seen_at: datetime, rule: Rule, legs: dict | None = None) -> Threshold | None:
    """出發日 dep 在 seen_at 當下的同期低價門檻（不含 seen_at 那一刻查到的價格）。route＝航線設定；
    legs＝官網單程價（official_fares.estimate 的結果），沒給就只看 Google 查過的。"""
    prices = [p for _, p in recent(store, route, seen_at, rule, *season(dep, rule))]
    return threshold(prices, route["absolute_threshold"], rule,
                     lambda: official_season(legs or {}, route, dep, seen_at, rule))
