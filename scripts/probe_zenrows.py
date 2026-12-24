"""ZenRows 一次性探測：抓 Google Flights 頁面能不能拿到跟 Bright Data 一樣的直飛實價（ADR 0005）。

只讀不寫：不改 prices.db、不 commit。最多 MAX_REQUESTS 個請求（免費方案每月 5,000 點）。
- 從 prices.db 挑幾趟最近幾小時查過、有直飛實價的行程（優先二到四月出發、不同航線），用同一個
  search_url() 請 ZenRows 打開，用同一個 parse()／select() 解析，比對價格。
- 第二輪：全部用住宅 IP（10 點），斷線就等幾秒重試，量成功率。

repo 是公開的，Actions 紀錄任何人都看得到：金鑰在網址參數裡，所以不印網址、不印回應原文，
連線錯誤只印例外類型，錯誤訊息與 header 一律先遮掉金鑰。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from farehunter import brightdata_flights as bd     # noqa: E402
from farehunter import chocodata_flights as cd      # noqa: E402

API = "https://api.zenrows.com/v1/"
MAX_REQUESTS = 16
TRIPS = 10
DEADLINE_S = 15 * 60
US = {"premium_proxy": "true", "proxy_country": "us"}     # 固定美國：歐洲出口會碰到 Google 同意頁
#: 第一輪結果：google.com 規定要用住宅 IP（REQS002），一頁 10 點；拿到的 2 頁價格完全相同，但常 0 秒斷線
LEVELS = [("住宅 IP", US)]
RETRY_WAITS_S = (3, 10)      # 斷線時等幾秒再試


def _key() -> str:
    key = os.environ.get("ZENROWS_API_KEY", "").strip()
    if not key:
        print("❌ 讀不到 ZENROWS_API_KEY（secret 名稱要一模一樣，存在 Actions secrets）")
        sys.exit(1)
    return key


def pick_trips(db_path: str) -> list[tuple]:
    """最近 6 小時查過直飛實價的行程：二到四月出發的優先，每條線先取一趟，不夠再補。"""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = con.execute(
        """SELECT origin, destination, depart_date, return_date, MIN(price), carriers, observed_at, provider
           FROM observations o
           WHERE source='google' AND fare_class='any' AND stops=0 AND return_date IS NOT NULL
             AND provider IN ('brightdata', 'gflights2', 'scrapingant', 'serpapi')
             AND julianday(observed_at) >= julianday('now', '-6 hours')
             AND depart_date >= date('now', '+2 day')
             AND observed_at = (SELECT MAX(observed_at) FROM observations x WHERE x.source='google'
                 AND x.fare_class='any' AND x.stops=0 AND x.origin=o.origin AND x.destination=o.destination
                 AND x.depart_date=o.depart_date AND x.return_date=o.return_date)
           GROUP BY origin, destination, depart_date, return_date
           ORDER BY substr(depart_date, 1, 7) NOT IN ('2027-02', '2027-03', '2027-04'),
                    observed_at DESC""").fetchall()
    first, rest, seen = [], [], set()
    for r in rows:
        (rest if r[:2] in seen else first).append(r)
        seen.add(r[:2])
    return (first + rest)[:TRIPS]


def _why(e: Exception) -> str:
    """例外的層層類型名稱（ConnectionError＞ProtocolError＞ConnectionResetError）。只取類型，不含網址。"""
    names, seen = [type(e).__name__], 0
    while seen < 4:
        seen += 1
        inner = next((a for a in (getattr(e, "reason", None), *getattr(e, "args", ())) if isinstance(a, Exception)),
                     None)
        if inner is None:
            break
        e = inner
        names.append(type(e).__name__)
    return "＞".join(names)


def scrape(key: str, url: str, extra: dict):
    for wait in (*RETRY_WAITS_S, None):
        t = time.monotonic()
        try:
            r = requests.get(API, params={"apikey": key, "url": url, **extra}, timeout=(10, 150))
            break
        except requests.RequestException as e:
            why = _why(e)
            if wait is None:
                return None, f"連線錯誤 {why}，{time.monotonic() - t:.1f} 秒，重試後仍失敗"
            print(f"      … 斷線 {why}（{time.monotonic() - t:.1f} 秒），等 {wait} 秒重試")
            time.sleep(wait)
    info = f"HTTP {r.status_code}，{len(r.content):,} bytes，{time.monotonic() - t:.1f} 秒"
    heads = [f"{k}={v[:30]}" for k, v in r.headers.items()
             if any(w in k.lower() for w in ("cost", "credit", "concurrency"))]
    if heads:
        info += "；" + "、".join(heads)
    if r.status_code != 200:
        try:
            d = r.json()
            info += f"；{d.get('code', '')} {d.get('title', '')}"
        except (ValueError, AttributeError):
            pass
        return None, cd._redact(info, key)
    return r.text, cd._redact(info, key)


def check(key: str, trip: tuple, name: str, extra: dict) -> bool:
    o, d, dep, ret, ref, _, at, prov = trip
    page, info = scrape(key, bd.search_url(o, d, dep, ret), extra)
    its = bd.parse(page) if page else []
    offers, _ = bd.select(o, d, dep, ret, its, None) if its else ([], None)
    got = min((x.price for x in offers if x.fare_class == "any"), default=None)
    print(f"  [{name}] {o}-{d} {dep}/{ret}：{info}")
    if got is None:
        print(f"      ✗ 沒拿到直飛價：解析 {len(its)} 個行程；{bd.page_hint(page) if page else ''}")
        return False
    print(f"      ✓ 直飛 {got:,.0f}（{prov} {at[11:16]}Z：{ref:,.0f}，差 {(got / ref - 1) * 100:+.1f}%；"
          f"解析 {len(its)} 個行程、直飛 {sum(i.nonstop for i in its)}）")
    return True


def main() -> int:
    key = _key()
    trips = pick_trips("prices.db")
    if not trips:
        print("❌ prices.db 裡最近 6 小時沒有可比對的 Google 直飛實價")
        return 1
    print("比對的行程：", "、".join(f"{t[0]}-{t[1]} {t[2]}" for t in trips))
    started, sent, pending = time.monotonic(), 0, list(trips)
    tally: dict[str, list[int]] = {}
    for name, extra in LEVELS:                     # 每一級都先試完全部，才看得出那一級的成功率
        failed = []
        for trip in pending:
            if sent >= MAX_REQUESTS - 1 or time.monotonic() - started > DEADLINE_S:
                break
            sent += 1
            ok = check(key, trip, name, extra)
            tally.setdefault(name, []).append(ok)
            if not ok:
                failed.append(trip)
        pending = failed
        if not pending:
            break
    print(f"\n結論（共 {sent} 個請求）：", "；".join(f"{k} {sum(v)}/{len(v)}" for k, v in tally.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
