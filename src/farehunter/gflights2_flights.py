"""google-flights2（RapidAPI）：警報的第二驗證來源，每月 150 次免費（ADR 0005）。

**為什麼有這支**：Bright Data（ADR 0004）驗證不到的警報——頁面上沒有那家航空、逾時、額度用完——
會以「未驗證」發出；2026-11-01～11-13 的 10 則未驗證警報有 3 則事後看是錯的。這裡在發出前
再問一次 Google Flights 的另一個入口。

**實測**（2026-11-14，跟 Bright Data 同一小時查過的兩趟）：KHH-NRT 11/30–12/07 捷星 11,114、
泰亞航 13,087、華航 14,468，KHH-OKA 01/15–01/17 捷星 7,478——4 個價格完全相同。

**回應的兩個坑**：`stops` 欄位連轉機航班都是 0，不能用——直飛看 `flights` 只有一段；
`price` 可能是字串 "unavailable"。航空公司代碼取班號前綴（"GK 18" → GK），不靠名稱對照。

**驗證一則要查兩次**（2026-12-25 起，見 Verifier._read）：搜尋結果只列去程，價格是「來回最低」，回程
可能要轉機，而且沒有直飛篩選可用。所以先搜尋，再對要驗證的那家航空查一次回程清單，取直飛回程的總價。

**額度**：免費方案每月 150 次（回應 header `X-RateLimit-Requests-Limit`），約 30 天重置。只用在
警報驗證：每輪最多 PER_RUN_MAX 則、每天 DAILY_MAX 次、近 30 天 WINDOW_MAX 次；不巡檢。帳本記在
api_usage（provider='gflights2'）。沒有 RAPIDAPI_KEY 時整支不做任何事；任何失敗都只記 log。

金鑰放在 header，不在網址；錯誤訊息仍一律遮罩，連線錯誤只留例外類型。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import requests

from . import brightdata_flights as bd
from . import calendar_hints
from .price_state import carrier_signature

log = logging.getLogger(__name__)

HOST = "google-flights2.p.rapidapi.com"
API_URL = f"https://{HOST}/api/v1/searchFlights"
RETURNS_URL = f"https://{HOST}/api/v1/getNextFlights"
PICKER_URL = f"https://{HOST}/api/v1/getCalendarPicker"
#: Picker 跟警報驗證共用同一份額度（帳本同一個 provider）。Picker 只在近 30 天用量低於這個數、
#: 今天用量低於 PICKER_DAILY_CEILING 時才抓，其餘留給警報驗證。每輪最多抓 1 段。
PICKER_WINDOW_CEILING = 90   # 留 40 次（20 則）給驗證；2026-12-25 驗證改成一則兩次，從 65 調高
PICKER_DAILY_CEILING = 3
PICKER_RETRY_HOURS = 23      # Picker 失敗後隔多久再試一次（2026-12-24 起整個功能壞掉，一天試 3 次都白費）
PROVIDER = "gflights2"
PICKER = PROVIDER + "-picker"      # provider_exhaustion 裡「Picker 正在失敗」的那一列；抓到就刪掉
WINDOW_DAYS = 30
WINDOW_MAX = 130             # 每月 150 次，留 20 次給手動探測與誤差
DAILY_MAX = 10
PER_RUN_MAX = 2              # 每輪最多驗證幾則
REQUESTS_PER_CHECK = 2       # 驗證一則最多幾次請求：搜尋＋回程清單
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 60


class GFlights2Error(bd.BrightDataError):
    pass


class GFlights2Timeout(GFlights2Error, bd.BrightDataTimeout):
    pass


@dataclass(frozen=True)
class Itinerary:
    """跟 brightdata_flights.Itinerary 同介面（select 用 price／nonstop／carriers）。"""
    price: float
    nonstop: bool
    airlines: tuple[str, ...]
    codes: tuple[str, ...]
    token: str = ""                    # 拿這個去程查回程清單用

    @property
    def carriers(self) -> str | None:
        if not self.codes or any(not c for c in self.codes):
            return None
        return ",".join(dict.fromkeys(self.codes))


def configured() -> bool:
    return bool(os.environ.get("RAPIDAPI_KEY", "").strip())


def fetch(origin: str, dest: str, depart: str, ret: str,
          session: requests.Session | None = None) -> dict:
    return _get(API_URL, {"departure_id": origin, "arrival_id": dest, "outbound_date": depart,
                          "return_date": ret, "travel_class": "ECONOMY", "adults": "1",
                          "currency": "TWD", "country_code": "TW", "language_code": "en-US"},
                session)


def fetch_returns(token: str, session: requests.Session | None = None) -> dict:
    """選定一個去程（搜尋結果的 next_token）之後的回程清單；每一筆的價格是來回總價。"""
    return _get(RETURNS_URL, {"next_token": token, "currency": "TWD", "country_code": "TW",
                              "language_code": "en-US"}, session)


def _get(url: str, params: dict, session=None) -> dict:
    """共用的 GET：金鑰在 header；錯誤訊息遮罩、連線錯誤只留例外類型。"""
    key = os.environ.get("RAPIDAPI_KEY", "").strip()
    if not key:
        raise GFlights2Error("missing RAPIDAPI_KEY")
    try:
        r = (session or requests).get(url, params=params,
                                      timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S),
                                      headers={"X-RapidAPI-Key": key, "X-RapidAPI-Host": HOST})
    except requests.RequestException as exc:
        kind = GFlights2Timeout if isinstance(exc, requests.Timeout) else GFlights2Error
        raise kind(f"transport: {type(exc).__name__}") from None
    if r.status_code != 200:
        raise GFlights2Error(f"HTTP {r.status_code}: {r.text}".replace(key, "***")[:200])
    try:
        body = r.json()
    except ValueError:
        raise GFlights2Error("HTTP 200 but not JSON") from None
    if not isinstance(body, dict) or body.get("status") is not True:
        msg = body.get("message") if isinstance(body, dict) else body
        raise GFlights2Error(f"status false: {msg}".replace(key, "***")[:200])
    return body


def fetch_picker(origin: str, dest: str, start: str, end: str, *, nights: int,
                 session=None) -> list[tuple[str, str, float]]:
    """getCalendarPicker：[start, end] 每個出發日「＋nights 晚」的最低價（含轉機、沒有航空公司）。

    只收回程日剛好是去程日＋nights、日期在範圍內、價格是正數的列——回應若變形，寧可少收。
    """
    body = _get(PICKER_URL, {"departure_id": origin, "arrival_id": dest, "start_date": start,
                             "end_date": end, "trip_type": "ROUND", "trip_days": str(nights),
                             "currency": "TWD", "country_code": "TW", "language_code": "en-US"},
                session)
    out = []
    for row in body.get("data") or []:
        try:
            dep, ret, price = str(row["departure"]), str(row["return"]), row["price"]
            ok = ((date.fromisoformat(ret) - date.fromisoformat(dep)).days == nights
                  and start <= dep <= end)
        except (KeyError, TypeError, ValueError):
            continue
        if ok and not isinstance(price, bool) and isinstance(price, (int, float)) and price > 0:
            out.append((dep, ret, float(price)))
    return out


def refresh_hints(store, now, *, fetcher=None) -> dict:
    """該重抓的 Picker 時間段抓一段（每輪最多 1 次請求），寫進 calendar_hints。

    哪一段該抓：那段日期裡、REFRESH_DAYS 天內抓到的線索不到一半；有好幾段時每天從不同的一段開始，
    其中一段一直失敗也不會擋住其他段。額度不夠（留給警報驗證）就不抓。
    失敗：隔 PICKER_RETRY_HOURS 小時才再試一次（skipped 記 "failing"），抓到就恢復正常；線索過期後
    巡檢不用它，照官網、快取和固定日期查。
    Picker 關閉（calendar_hints.ENABLED＝False）時不連外、不記用量，skipped 記 "off"。
    """
    stats = {"requests": 0, "ok": 0, "hints": 0, "errors": 0, "skipped": ""}
    if not calendar_hints.ENABLED:
        stats["skipped"] = "off"
        return stats
    day = now.date()
    window = store.api_usage_since(PROVIDER, (day - timedelta(days=WINDOW_DAYS - 1)).isoformat())
    today = store.api_usage_since(PROVIDER, day.isoformat())
    if window >= PICKER_WINDOW_CEILING or today >= PICKER_DAILY_CEILING:
        stats["skipped"] = "quota"
        return stats
    stamp = now.isoformat(timespec="seconds")
    failing = store.exhaustion(PICKER)
    if failing and now - datetime.fromisoformat(failing[1]) < timedelta(hours=PICKER_RETRY_HOURS):
        stats["skipped"] = "failing"
        return stats
    since = (now - timedelta(days=calendar_hints.REFRESH_DAYS)).isoformat(timespec="seconds")
    windows = [(o, d, start.isoformat(), end.isoformat())
               for start, end in calendar_hints.windows(day) for o, d in calendar_hints.ROUTES]
    due = [w for w in windows if store.calendar_hints_fresh(*w, since) < calendar_hints.WINDOW_DAYS // 2]
    if not due:
        stats["skipped"] = "fresh"
        return stats
    o, d, start, end = due[day.toordinal() % len(due)]
    stats["requests"] = 1
    ok = False
    try:
        rows = (fetcher or fetch_picker)(o, d, start, end, nights=calendar_hints.STAY_NIGHTS)
        if not rows:
            raise GFlights2Error("picker returned no usable rows")
        store.record_calendar_hints(o, d, rows, stamp)
        store.clear_exhausted(PICKER)
        ok = True
        stats["ok"], stats["hints"] = 1, len(rows)
    except GFlights2Error as exc:
        stats["errors"] = 1
        log.warning("google-flights2 Picker %s→%s %s~%s: %s", o, d, start, end, exc)
    except Exception as exc:
        stats["errors"] = 1
        log.warning("google-flights2 Picker %s→%s 意外失敗：%s", o, d, type(exc).__name__)
    finally:
        store.record_api_usage(PROVIDER, day.isoformat(), ok=ok)
        if not ok:
            store.record_exhausted(PICKER, stamp)
    return stats


def _code(flight_number) -> str:
    """'GK 18' → 'GK'；看不懂就空字串（那個行程的 carriers 會是 None，不寫入）。"""
    head = str(flight_number or "").strip().split(" ")[0].upper()
    return head if len(head) == 2 and head.isalnum() else ""


def parse(body: dict) -> list[Itinerary]:
    """回應裡的航班（搜尋結果是去程，fetch_returns 的是回程）。nonstop 只代表列出來的這一程直飛。"""
    its = ((body.get("data") or {}).get("itineraries") or {}) if isinstance(body, dict) else {}
    out = []
    for group in ("topFlights", "otherFlights"):
        for it in its.get(group) or []:
            price, legs = it.get("price"), it.get("flights") or []
            if isinstance(price, bool) or not isinstance(price, (int, float)) or not legs:
                continue                      # "unavailable" 之類
            out.append(Itinerary(price=float(price), nonstop=len(legs) == 1,
                                 airlines=tuple(str(f.get("airline") or "") for f in legs),
                                 codes=tuple(_code(f.get("flight_number")) for f in legs),
                                 token=str(it.get("next_token") or "")))
    return out


class Verifier(bd.Verifier):
    """只做警報驗證（verify_alert／recent_match／checked_recently），不巡檢。"""
    provider = PROVIDER
    label = "google-flights2"
    #: JSON API：空結果就是沒有，再查也一樣，而且每月只有 150 次——不重查（Bright Data 的是 1）
    unparsed_retries = 0

    def _allowance(self) -> int:
        day = self.now.date()
        window = self.store.api_usage_since(
            self.provider, (day - timedelta(days=WINDOW_DAYS - 1)).isoformat())
        today = self.store.api_usage_since(self.provider, day.isoformat())
        return max(0, min(PER_RUN_MAX, (DAILY_MAX - today) // REQUESTS_PER_CHECK,
                          (WINDOW_MAX - window) // REQUESTS_PER_CHECK))

    def _default_fetch(self):
        return fetch

    def _read(self, body, want_carriers: str | None) -> list | None:
        """去程清單，其中只有「查過回程、確定有直飛回程」的那一個算直飛，價格換成去回都直飛的總價。

        搜尋結果的價格是來回最低，回程可能要轉機（2026-12-24 實測 KHH-KIX 02/01–02/04：12,102 是轉機
        回程，直飛回程最低 14,485）。只查要驗證的那家航空最便宜的直飛去程；其他去程沒查過回程，
        不知道去回都直飛要多少錢，一律不當直飛，免得寫進錯的價格。"""
        its = parse(body)
        if not its:
            return None
        want = carrier_signature(want_carriers)
        out = [i for i in its if i.nonstop and i.token
               and (want is None or carrier_signature(i.carriers) == want)]
        best = min(out, key=lambda i: i.price, default=None)
        total = self._nonstop_return_total(best.token) if best else None
        checked = [replace(best, price=total)] if total is not None else []
        return checked + [replace(i, nonstop=False) for i in its if i is not best or total is None]

    def _nonstop_return_total(self, token: str) -> float | None:
        """選定這個去程後，直飛回程的最低來回總價；沒有直飛回程就 None。這次請求另外記帳。"""
        self.stats["requests"] += 1
        ok = False
        try:
            totals = [i.price for i in parse(fetch_returns(token)) if i.nonstop]
            ok = True
        finally:
            self.store.record_api_usage(self.provider, self.now.date().isoformat(), ok=ok)
        return min(totals, default=None)

    def sweep(self, candidates, routes) -> None:      # 額度只給警報驗證
        return None
