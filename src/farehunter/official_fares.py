"""各家航空官網的單程票價合起來，挑出「來回最便宜」的日子給巡檢先查（ADR 0005）。

來源是虎航（tigerair_calendar，未稅）和捷星（jetstar_calendar，含稅）。兩家先換成同一把尺——估計的含稅實價
——同一天取便宜的那家；去程和回程可以是不同家，Google 也會這樣組。

**估價只決定先查哪幾天，以及同期樣本不足時當「平常價」用**（seasonal）：不寫進價格資料，本身不發警報，
查到 Google 直飛實價才算數。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS

#: 虎航官網價未稅：Google 實價比官網去回加總多的中位數，八條線都在 2,300–2,800（2026-12-24），每段加一半
TIGERAIR_FEE = 1250
#: 捷星官網價含稅：Google 實價中位是去回加總的 1.04 倍（37 趟，10–90% 是 0.95–1.08，2026-12-24）
JETSTAR_RATIO = 1.04
#: 估價超過上限這個倍數的組合不挑：估得沒那麼準，差一點的照樣查
CAP_SLACK = 1.15
#: 每條線最多排幾個線索（冷門線巡檢取兩倍，見 chocodata_flights）。第一次查官網前 8 便宜的日子，每 100 次
#: 換到 18 則通知；第 9–20 名 4 則，更後面的 108 次一則都沒有（2026-12-11～24）
PER_ROUTE = 8
MIN_LEAD_DAYS = 2            # 太近的出發日不查（同 brightdata_flights.MIN_LEAD_DAYS）


def estimate(tigerair: dict, jetstar: dict) -> dict:
    """兩家的單程價 {(出發地, 目的地, 日期): 價格} → 估計的含稅單程價，同一天取便宜的那家。"""
    out = {k: p + TIGERAIR_FEE for k, p in tigerair.items()}
    for k, p in jetstar.items():
        out[k] = min(p * JETSTAR_RATIO, out.get(k, float("inf")))
    return out


def total(legs: dict, origin: str, dest: str, depart: str, ret: str) -> float | None:
    """這一趟官網去回加總的估價；哪一段沒有票價就 None。"""
    out, back = legs.get((origin, dest, depart)), legs.get((dest, origin, ret))
    return None if out is None or back is None else out + back


def totals(legs: dict, origin: str, dest: str, first: str, last: str) -> list[float]:
    """出發日在 [first, last]、住 MIN_STAY_NIGHTS～MAX_STAY_NIGHTS 晚的每一種去回組合的估價；沒有票價的
    日子略過。同期低價在 Google 查過的趟數不夠時拿它當行情（seasonal）。"""
    out, day, end = [], date.fromisoformat(first), date.fromisoformat(last)
    while day <= end:
        go = legs.get((origin, dest, day.isoformat()))
        if go is not None:
            for n in range(MIN_STAY_NIGHTS, MAX_STAY_NIGHTS + 1):
                back = legs.get((dest, origin, (day + timedelta(days=n)).isoformat()))
                if back is not None:
                    out.append(go + back)
        day += timedelta(days=1)
    return out


def pairs(legs: dict, origin: str, dest: str, *, earliest: str, cap: float | None = None,
          limit: int = PER_ROUTE) -> list[tuple[str, str]]:
    """這條線要優先查的 (去程日, 回程日)：去回加總由低到高，每個去程日只取一個。

    回程住 MIN_STAY_NIGHTS～MAX_STAY_NIGHTS 晚；同一個去程日取加總最低的回程（同價取晚數
    接近 5 晚的）。cap：直飛來回實價的上限（門檻 × CAP_RATIO）；估價超過它的 CAP_SLACK 倍就不挑。
    """
    out_legs = {dep: p for (o, d, dep), p in legs.items() if (o, d) == (origin, dest)}
    back = {dep: p for (o, d, dep), p in legs.items() if (o, d) == (dest, origin)}
    best = []
    for dep, p_out in out_legs.items():
        if dep < earliest:
            continue
        d0 = date.fromisoformat(dep)
        choice = None
        for n in range(MIN_STAY_NIGHTS, MAX_STAY_NIGHTS + 1):
            ret = (d0 + timedelta(days=n)).isoformat()
            if ret in back:
                key = (p_out + back[ret], abs(n - 5))
                if choice is None or key < choice[0]:
                    choice = (key, ret)
        if choice is None:
            continue
        total = choice[0][0]
        if cap is not None and total > cap * CAP_SLACK:
            continue
        best.append((total, dep, choice[1]))
    best.sort()
    return [(dep, ret) for _, dep, ret in best[:limit]]


def put_first(queue: list, trips) -> int:
    """把線索行程 (去程日, 回程日) 排到巡檢佇列最前面（就地修改）；回傳排了幾個。

    已經在佇列裡的行程搬到前面、保留原本的航空公司欄位（快取候選有）；不重複。
    """
    trips = list(dict.fromkeys(trips))
    if not trips:
        return 0
    have = {(dep, ret): carriers for dep, ret, carriers in queue}
    picked = set(trips)
    queue[:] = ([(dep, ret, have.get((dep, ret))) for dep, ret in trips]
                + [t for t in queue if (t[0], t[1]) not in picked])
    return len(trips)


def hints(legs: dict, routes, now: datetime, caps: dict, *, limit: int) -> dict:
    """每條線的線索 {(o, d): [(去程日, 回程日), ...]}；沒有線索的線不列。"""
    earliest = (now.date() + timedelta(days=MIN_LEAD_DAYS)).isoformat()
    out = {}
    for o, d in routes:
        got = pairs(legs, o, d, earliest=earliest, cap=caps.get((o, d)), limit=limit)
        if got:
            out[(o, d)] = got
    return out
