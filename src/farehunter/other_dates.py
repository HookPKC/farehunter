"""通知裡「同價位的其他日期」：同一條線、價格差不多的其他出發日，讓收到的人有得選（2026-12-27）。

**為什麼**：近一個月 97 則通知有 38 則要住 8–10 晚，只給一組日期常常不能去；當時多半還有別的日子是同樣的價格。

**價格從哪來**：LOOK_DAYS 天內巡檢查過的用 Google 直飛實價；沒查過、或查過之後官網漲了 RISE 以上的，用官網
（虎航、捷星）去回加總的估價，通知裡標「約」。查過沒有直飛的不列。估價跟同一時間查到的實價比：會被列出來的那種
便宜組合，實價中位高 2.7%、九成在 +7% 以內（2026-12-25～27，75 趟），所以估價要比通知的價格低一點才列。

只決定通知多寫哪幾行，不影響發不發、也不寫進價格資料。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import official_fares
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS

LIMIT = 4                    # 最多列幾個
LOOK_DAYS = 2                # 這幾天內查到的實價還算數：便宜的多半一兩天就沒了
SAME = 1.05                  # 實價 ≤ 通知的價格 × 這個數＝同價位
SAME_ESTIMATE = 1.02         # 估價 ≤ 通知的價格 × 這個數（實價通常比估價高一點）
RISE = 0.03                  # 查過之後官網漲這麼多，那次的實價就不算數


@dataclass(frozen=True)
class OtherDate:
    depart: str
    ret: str
    price: float
    estimated: bool

    @property
    def nights(self) -> int:
        return (date.fromisoformat(self.ret) - date.fromisoformat(self.depart)).days


def _price(look, estimate: float | None, price: float) -> tuple[float, bool] | None:
    """這一趟現在多少錢（價格, 是不是估價）；不是同價位、沒有直飛或沒有資料 → None。"""
    if look is not None:
        _, real, then = look
        if real is None:
            return None
        if not (estimate and then and estimate > then * (1 + RISE)):
            return (real, False) if real <= price * SAME else None
    return (estimate, True) if estimate is not None and estimate <= price * SAME_ESTIMATE else None


def find(store, legs: dict, now: datetime, origin: str, dest: str, depart: str, ret: str,
         price: float) -> list[OtherDate]:
    """跟這則通知（depart～ret、price）同價位的其他日期，便宜的在前，每個出發日只列一個。
    同一個出發日有好幾種回程時取最便宜的（差不到一百元就取晚數接近 5 晚的）。"""
    looks = store.trip_looks(origin, dest, (now - timedelta(days=LOOK_DAYS)).isoformat(timespec="seconds"))
    earliest = (now.date() + timedelta(days=official_fares.MIN_LEAD_DAYS)).isoformat()
    days = {dep for dep, _ in looks} | {dep for o, d, dep in legs if (o, d) == (origin, dest)}
    out = []
    for dep in days:
        if dep < earliest:
            continue
        first, options = date.fromisoformat(dep), []
        for nights in range(MIN_STAY_NIGHTS, MAX_STAY_NIGHTS + 1):
            back = (first + timedelta(days=nights)).isoformat()
            if (dep, back) == (depart, ret):
                continue
            found = _price(looks.get((dep, back)), official_fares.total(legs, origin, dest, dep, back), price)
            if found:
                options.append((round(found[0], -2), abs(nights - 5), OtherDate(dep, back, *found)))
        if options:
            out.append(min(options, key=lambda x: x[:2])[2])
    return sorted(out, key=lambda x: (round(x.price, -2), x.depart))[:LIMIT]
