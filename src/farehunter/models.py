"""Shared data models."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# Near-term planning window (days ahead) shared by the fare calendar (export_web)
# AND the intelligence ranking (intelligence.py) so Hero / Recommended / Cheapest
# are computed over an IDENTICAL set of offers and can never diverge. Anything
# beyond this window belongs to the year-view monthly strip, not the calendar.
NEAR_TERM_DAYS = 90

# 只通知、只推薦住這麼多晚的來回行程（使用者決定：2026-11-12 是 2–10 晚，2026-12-28 改成 3–7 晚——
# 近一個月的通知有四成是住 8–10 晚，用不到）。單一來源：抓價（parse_offers 優先留範圍內的）、警報、
# 各家巡檢與官網線索、同期行情、通知附的其他日期、每日摘要、看板的價格格子／目前最低／便宜日／每月最低、
# 推薦排名都用這一組。歷史統計與走勢不受影響。沒有回程日的列（單程、舊資料）無從判斷，一律放行。
# 改範圍時一起看 seasonal.Rule.official_min：官網湊得出的去回組合數會跟著變。
MIN_STAY_NIGHTS, MAX_STAY_NIGHTS = 3, 7
#: 同一條規則的 SQL 版本（欄位名固定是 depart_date／return_date；只由常數組成）
STAY_SQL = ("(return_date IS NULL OR return_date = '' OR "
            "julianday(return_date) - julianday(depart_date) "
            f"BETWEEN {MIN_STAY_NIGHTS} AND {MAX_STAY_NIGHTS})")


def stay_ok(depart_date: str, return_date: str | None) -> bool:
    """停留晚數在通知／推薦的範圍內；沒有回程日或日期壞掉時放行（不猜）。"""
    if not return_date:
        return True
    from datetime import date
    try:
        nights = (date.fromisoformat(return_date[:10]) - date.fromisoformat(depart_date[:10])).days
    except ValueError:
        return True
    return MIN_STAY_NIGHTS <= nights <= MAX_STAY_NIGHTS


@dataclass
class Offer:
    """A single fare observation, flattened to the fields we track."""
    origin: str
    destination: str
    depart_date: str          # YYYY-MM-DD
    return_date: Optional[str]
    price: float
    currency: str
    carriers: str             # e.g. "CI" or "CI,BR"
    stops: int
    duration: str             # minutes as string, e.g. "190" (source-dependent)
    link: str = ""            # booking deep link, if the source provides one
    fare_class: str = "any"   # "any" = cheapest overall, "full" = full-service carriers
    source: str = "aviasales" # "aviasales" cache | "google" real-price calendar
    provider: Optional[str] = None  # exact API: serpapi|scrapedo|brightdata|searchapi|travelpayouts
