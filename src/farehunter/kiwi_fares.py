"""Kiwi 公開查詢服務：巡檢線索（ADR 0005，2026-12-28）。

**為什麼有這支**：官網線索只有虎航和捷星，但台北飛東京最便宜的票有六成是樂桃、酷航、泰獅航這些別家的；
google-flights2 的日曆線索（Picker）又在 2026-12-24 壞掉。Kiwi.com 開放一個給 AI 代理用的查詢服務，不用金鑰，
一次就能問「某條線、某段出發日、去回都直飛、住幾晚」最便宜的 15 個行程，約 1 秒。

**只當線索**：Kiwi 的價格不是 Google 的價格（實測 24 趟，Google 中位便宜 7%），所以只存在 kiwi_fares 表、
只決定巡檢先查哪幾天；不進價格資料、不顯示、不發警報，查到 Google 直飛實價才算數。打 GOOGLE_RATIO 折之後
「是通知門檻的幾倍」跟 Google 實際的倍數很接近（多半差 0.05 以內），排隊就看這個（sweep_plan）。

**怎麼輪**：未來約四個月切成 WINDOWS 段，每輪每條線問 PER_RUN 段，兩小時輪完一遍（問更勤、問更遠都沒什麼好處，
ADR 0005 文末）。Kiwi 沒公布使用上限，所以問得慢；連續失敗 GIVE_UP 次這輪就不再問，整輪都失敗就隔 RETRY_HOURS 再試。舊線索過了 STALE_HOURS 就不用，
服務停掉時自然退回沒有 Kiwi 的做法。

**一個一個問，不要平行**：問太快時它不報錯，只回空的清單（2026-12-28：三個同時問，80 次有 42 次是空的；一個接一個、
間隔 0.5 秒，連問 56 次都正常）。跟「真的沒有班次」長得一樣，所以空的一律當作沒回答：舊線索留著，另外計數。

端點：POST https://mcp.kiwi.com（MCP over HTTP，JSON-RPC 2.0，不用登入），工具 search-flight。參數名稱改過
（2026-10 的 curr、departureDateFlexRange 現在不認得，會被默默忽略），所以回來的每一筆都要核對幣別、直飛、
日期和晚數；整批都不對就當失敗，不要拿錯的線索去查。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta

import requests

from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS, stay_ok

log = logging.getLogger(__name__)

URL = "https://mcp.kiwi.com"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
           "User-Agent": "fare-check/1.0"}
TOOL = "search-flight"
NAME = "kiwi"                # provider_exhaustion 裡「整輪都失敗」的那一列；有一次成功就刪掉
CURRENCY = "TWD"

LEAD_DAYS = 3                # 第一段從幾天後開始
WINDOW_DAYS = 30
WINDOWS = 4
PER_RUN = 2                  # 每輪每條線問幾段；WINDOWS 要能被它整除
STALE_HOURS = 12
GIVE_UP = 2
RETRY_HOURS = 3
#: Google 實價大約是 Kiwi 的幾倍（24 趟的中位數，2026-12-28；中間八成在 0.88–1.04）
GOOGLE_RATIO = 0.93
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 25
PAUSE_S = 0.5                # 兩個請求之間停一下


class KiwiError(RuntimeError):
    pass


def windows(now: datetime) -> list[tuple[date, date]]:
    """這一輪要問的出發日範圍（含頭尾）：PER_RUN 段平均分開，每小時各往後移一段。"""
    hour, step = int(now.timestamp() // 3600), WINDOWS // PER_RUN
    starts = [now.date() + timedelta(days=LEAD_DAYS + WINDOW_DAYS * ((hour + i * step) % WINDOWS))
              for i in range(PER_RUN)]
    return [(first, first + timedelta(days=WINDOW_DAYS - 1)) for first in starts]


def fetch(origin: str, dest: str, first: date, last: date, session=None) -> list:
    """出發日在 [first, last] 最便宜的直飛來回（原始回應的行程清單）。錯誤只留狀態碼、例外類型或錯誤訊息。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": TOOL, "arguments": {
        "flyFrom": origin, "flyTo": dest, "departureDate": first.strftime("%d/%m/%Y"),
        "departureDateTo": last.strftime("%d/%m/%Y"), "nights_in_dst_from": MIN_STAY_NIGHTS,
        "nights_in_dst_to": MAX_STAY_NIGHTS, "max_sector_stopovers": 0, "adults": 1, "currency": CURRENCY,
        "cabinClass": "M", "sort": "price", "locale": "en"}}}
    try:
        r = (session or requests).post(URL, json=body, headers=HEADERS, timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
    except requests.RequestException as exc:
        raise KiwiError(f"transport: {type(exc).__name__}") from None
    if r.status_code != 200:
        raise KiwiError(f"HTTP {r.status_code}")
    return _itineraries(r.text)


def _itineraries(text: str) -> list:
    """回應本文（JSON，或 SSE 的 data: 行）→ 行程清單。"""
    text = text.strip()
    if not text.startswith("{"):
        text = "\n".join(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
    try:
        message = json.loads(text)
        if message.get("error"):
            raise KiwiError(f"rpc error: {str(message['error'])[:160]}")
        result = message["result"]
        if result.get("isError"):
            raise KiwiError(f"tool error: {str(result.get('content'))[:160]}")
        found = result.get("structuredContent")
        if found is None:
            found = json.loads(next(c["text"] for c in result["content"] if c.get("type") == "text"))
        if isinstance(found, dict):
            if found.get("error"):
                raise KiwiError(f"search error: {str(found['error'])[:160]}")
            found = found["itineraries"]
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        raise KiwiError("unexpected body shape") from None
    if not isinstance(found, list):
        raise KiwiError("unexpected body shape")
    return found


def parse(itineraries: list, first: date, last: date) -> list[tuple[str, str, float]]:
    """行程清單 → [(去程日, 回程日, 台幣價)]，同一組日期取最便宜的。只收去回都直飛、台幣、日期和晚數都在
    範圍內的；有行程卻一筆都不合就丟 KiwiError（多半是參數改名、條件被忽略了）。"""
    best: dict = {}
    for it in itineraries:
        try:
            out, back = it["outbound"], it["inbound"]
            dep, ret, price = out["departureTime"][:10], back["departureTime"][:10], float(it["price"])
            ok = (out["stops"] == 0 and back["stops"] == 0 and str(it["priceFormatted"]).endswith(CURRENCY)
                  and first <= date.fromisoformat(dep) <= last and stay_ok(dep, ret) and price > 0)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if ok:
            best[(dep, ret)] = min(price, best.get((dep, ret), price))
    if itineraries and not best:
        raise KiwiError(f"{len(itineraries)} 筆行程都不符合條件（參數可能又改名了）")
    return [(dep, ret, price) for (dep, ret), price in best.items()]


def collect(store, now: datetime, routes, *, fetcher=None, pause=None) -> dict:
    """每條線問這一輪的那幾段，寫進 kiwi_fares（同一段整批換新）。回傳統計。

    empty：回空清單的次數（問太快或真的沒班次，分不出來；舊線索留著）。
    skipped："failing"＝上次整輪都沒問到，還沒到再試的時間。
    """
    stats = {"requests": 0, "ok": 0, "trips": 0, "empty": 0, "errors": 0, "skipped": ""}
    failing = store.exhaustion(NAME)
    if failing and now - datetime.fromisoformat(failing[1]) < timedelta(hours=RETRY_HOURS):
        stats["skipped"] = "failing"
        return stats
    stamp = now.isoformat(timespec="seconds")
    pause, in_a_row = PAUSE_S if pause is None else pause, 0
    asks = [(o, d, first, last) for first, last in windows(now) for o, d in dict.fromkeys(routes)]
    for i, (o, d, first, last) in enumerate(asks):
        if in_a_row >= GIVE_UP:
            break
        if i and pause:
            time.sleep(pause)
        stats["requests"] += 1
        try:
            trips = parse((fetcher or fetch)(o, d, first, last), first, last)
        except Exception as exc:
            in_a_row += 1
            stats["errors"] += 1
            log.warning("Kiwi %s→%s：%s", o, d, exc if isinstance(exc, KiwiError) else type(exc).__name__)
            continue
        in_a_row = 0
        if not trips:
            stats["empty"] += 1
            continue
        stats["ok"] += 1
        stats["trips"] += len(trips)
        store.record_kiwi_fares(o, d, first.isoformat(), last.isoformat(), trips, stamp)
    if stats["ok"]:
        store.clear_exhausted(NAME)
    elif stats["requests"]:
        store.record_exhausted(NAME, stamp)
    return stats
