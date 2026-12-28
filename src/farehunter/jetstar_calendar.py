"""捷星官網票價日曆：巡檢線索（ADR 0005，2026-12-25）。

**為什麼有這支**：近兩週照新規則會發的通知約六分之一是捷星，但巡檢只知道虎航哪天便宜，捷星全靠碰運氣。
捷星官網自己用的票價快取（farecache）不用金鑰，一次請求回一個方向半年內每天的最低單程價。

**只當線索**，跟虎航官網日曆（tigerair_calendar）一樣：兩家的價格換算後合在一起（official_fares），只決定
巡檢先查哪幾天；不寫進資料庫、不顯示、不發警報，查到 Google 直飛實價才算數。只用這一輪抓到的資料：
抓不到就沒有捷星線索，其他照舊。

端點：GET https://digitalapi.jetstar.com/v1/farecache/flights/batch/availability-with-fareclasses
回應是 list，每個元素有 currencyCode 和 routes[「出發＋抵達」小寫].flights[YYYYMMDD] → 當天的航班
（price、soldOut、stopCount）。那個方向整段時間都沒有班次時回 HTTP 409 Conflict（2026-12-24：OKA→KHH
查四月以後），不是限速。

**價格**：單程、含稅（includeFees=true），從台灣出發是台幣、從日本出發是日幣。這裡換成台幣，換算率用固定值——
只拿來排先後，差幾個百分點沒關係。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

import requests

log = logging.getLogger(__name__)

API_URL = "https://digitalapi.jetstar.com/v1/farecache/flights/batch/availability-with-fareclasses"
#: 識別字串不寫專案名稱。這個寫法是實測出來的：fare-check/1.0、Mozilla/5.0 (compatible; …) 都會被晾到逾時（2026-12-28）
HEADERS = {"Accept": "application/json", "culture": "en-AU", "Origin": "https://www.jetstar.com",
           "Referer": "https://www.jetstar.com/au/en/home",
           "User-Agent": "fare-check (+github actions; 8 requests/hour)"}
#: 我們的航線裡捷星有直飛的：近 30 天 Google 查得到捷星的就這四條
ROUTES = (("KHH", "NRT"), ("KHH", "OKA"), ("TPE", "NRT"), ("TPE", "KIX"))
HORIZON_DAYS = 180           # 一次請求最遠試過 180 天，約 0.5 秒
MIN_LEAD_DAYS = 2
#: 其他幣別換成台幣。2026-12：1 日圓約 0.205 台幣
TWD_PER = {"TWD": 1.0, "JPY": 0.205}
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 20
PAUSE_S = 1.0                # 兩個請求之間停一下


class JetstarError(RuntimeError):
    pass


def fetch(origin: str, dest: str, start: str, end: str, session=None) -> list:
    """一個方向 [start, end] 的每日票價（原始回應）；整段都沒有班次回空清單。錯誤只留狀態碼或例外類型。"""
    try:
        r = (session or requests).get(API_URL, headers=HEADERS, timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S),
                                      params={"flightCount": "1", "includeSoldOut": "true",
                                              "requestType": "Original", "from": start, "end": end,
                                              "departures": origin, "arrivals": dest,
                                              "direction": "outbound", "paxCount": "1", "includeFees": "true"})
    except requests.RequestException as exc:
        raise JetstarError(f"transport: {type(exc).__name__}") from None
    if r.status_code == 409:
        return []
    if r.status_code != 200:
        raise JetstarError(f"HTTP {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        raise JetstarError("HTTP 200 but not JSON") from None
    if not isinstance(body, list):
        raise JetstarError("unexpected body shape")
    return body


def parse(body: list, origin: str, dest: str) -> dict:
    """原始回應 → {日期: 當天直飛最低單程價（台幣）}。賣完、要轉機、幣別不認得、看不懂的都跳過。"""
    out: dict = {}
    for block in body:
        try:
            rate = TWD_PER[block["currencyCode"]]
            flights = block["routes"][f"{origin}{dest}".lower()]["flights"]
            for ymd, rows in flights.items():
                day = datetime.strptime(ymd, "%Y%m%d").date().isoformat()
                fares = [float(x["price"]) for x in rows or []
                         if x.get("price") and not x.get("soldOut") and not x.get("stopCount")]
                if fares and min(fares) > 0:
                    out[day] = min(fares) * rate
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def collect(routes, now: datetime, *, fetcher=None, pause=None) -> tuple[dict, dict]:
    """抓捷星有飛的航線，去回兩個方向各一個請求。回傳 ({(出發地, 目的地, 日期): 單程價}, 統計)。

    任何一個方向失敗只少那一半：那條線湊不出去回，就沒有捷星線索。
    """
    mine = [r for r in dict.fromkeys(routes) if r in ROUTES]
    ways = [w for o, d in mine for w in ((o, d), (d, o))]
    start = (now.date() + timedelta(days=MIN_LEAD_DAYS)).isoformat()
    end = (now.date() + timedelta(days=HORIZON_DAYS)).isoformat()
    stats = {"requests": 0, "ok": 0, "legs": 0, "errors": 0}
    legs: dict = {}
    pause = PAUSE_S if pause is None else pause
    for i, (o, d) in enumerate(ways):
        if i and pause:
            time.sleep(pause)
        stats["requests"] += 1
        try:
            got = parse((fetcher or fetch)(o, d, start, end), o, d)
        except JetstarError as exc:
            stats["errors"] += 1
            log.warning("捷星官網 %s→%s：%s", o, d, exc)
            continue
        except Exception as exc:
            stats["errors"] += 1
            log.warning("捷星官網 %s→%s 意外失敗：%s", o, d, type(exc).__name__)
            continue
        stats["ok"] += 1
        legs.update({(o, d, day): p for day, p in got.items()})
    stats["legs"] = len(legs)
    return legs, stats
