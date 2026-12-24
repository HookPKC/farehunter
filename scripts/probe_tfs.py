"""一次性探測：抓 Google Flights 頁面時，tfs= 指定航班 vs 現在的 q= 英文句子，哪個成功率高、價格一不一樣。

ScrapingAnt／Bright Data／ZenRows 各抓幾趟，同一趟兩種網址交錯送。只讀不寫；不印金鑰與網址。
"""
import base64
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd     # noqa: E402


def tfs(o, d, dep, ret, nonstop=(True, True)):
    """Google Flights 網址的 tfs 參數（protobuf）：來回、1 位成人、經濟艙；nonstop＝(去程, 回程) 是否只要直飛。"""
    def seg(a, b, day, only):
        body = b"\x12\x0a" + day.encode() + (b"\x28\x00" if only else b"")
        body += b"\x6a\x07\x08\x01\x12\x03" + a.encode() + b"\x72\x07\x08\x01\x12\x03" + b.encode()
        return b"\x1a" + bytes([len(body)]) + body
    raw = b"\x08\x1c\x10\x02" + seg(o, d, dep, nonstop[0]) + seg(d, o, ret, nonstop[1]) + b"\x40\x01\x48\x01\x70\x01\x98\x01\x01"
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def tfs_url(o, d, dep, ret, nonstop=(True, True)):
    return f"https://www.google.com/travel/flights?tfs={tfs(o, d, dep, ret, nonstop)}&curr=TWD&hl=en&gl=tw"


def ds1(page):
    """ds:1 資料區塊：('錯誤'|'航班'|'沒有'|'看不懂', 航班列數, 去程直飛最低價)。"""
    import json
    import re
    for m in re.finditer(r"AF_initDataCallback\((\{.*?\})\);", page, re.S):
        b = m.group(1)
        k = re.search(r"key:\s*'([^']+)'", b)
        if not k or k.group(1) != "ds:1":
            continue
        if "ErrorResponse" in b:
            return "錯誤（被節流）", 0, None
        d = re.search(r"data:(.*?), sideChannel", b, re.S)
        try:
            pay = json.loads(d.group(1))
        except (ValueError, AttributeError):
            return "看不懂", 0, None
        rows = [r for i in (2, 3) if isinstance(pay, list) and len(pay) > i and isinstance(pay[i], list) and pay[i]
                for r in (pay[i][0] or [])]
        best = None
        for r in rows:
            try:
                price = r[1][0][-1]
                if len(r[0][2]) == 1 and (best is None or price < best):
                    best = price
            except (IndexError, TypeError):
                pass
        return "航班", len(rows), best
    return "沒有", 0, None


def brightdata(url):
    return requests.post("https://api.brightdata.com/request", timeout=(10, 90),
                         headers={"Authorization": f"Bearer {os.environ['BRIGHTDATA_API_KEY']}"},
                         json={"zone": os.environ.get("BRIGHTDATA_ZONE") or "mcp_unlocker", "url": url, "format": "raw"})


def scrapingant(url):
    return requests.get("https://api.scrapingant.com/v2/general", timeout=(10, 100),
                        headers={"x-api-key": os.environ["SCRAPINGANT_API_KEY"]},
                        params={"url": url, "browser": "true", "proxy_country": "US"})


def zenrows(url):
    return requests.get("https://api.zenrows.com/v1/", timeout=(10, 90),
                        params={"apikey": os.environ["ZENROWS_API_KEY"], "url": url,
                                "premium_proxy": "true", "proxy_country": "us"})


def once(call, url, trip):
    t = time.monotonic()
    try:
        r = call(url)
    except Exception as e:
        return None, f"連線錯誤 {type(e).__name__}"
    secs = time.monotonic() - t
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}（{secs:.0f} 秒）"
    its = bd.parse(r.text)
    offers, _ = bd.select(*trip, its, None) if its else ([], None)
    got = min((x.price for x in offers if x.fare_class == "any"), default=None)
    note = f"{len(its)} 個行程、直飛 {sum(i.nonstop for i in its)}" if its else \
        f"解析不到：{bd.page_hint(r.text)}，ds:1 {'有' if 'ds:1' in r.text else '無'}"
    return got, f"{note}（{len(r.text):,} 字、{secs:.0f} 秒）"


def main():
    con = sqlite3.connect("file:prices.db?mode=ro", uri=True)
    pick = con.execute("""SELECT origin, destination, depart_date, return_date FROM observations
        WHERE source='google' AND fare_class='any' AND stops=0 AND observed_at >= datetime('now','-20 hours')
          AND depart_date >= date('now','+3 day') GROUP BY 1,2 ORDER BY 1,2""").fetchall()
    print("一、ScrapingAnt 的失敗頁，ds:1 裡有沒有航班")
    for trip in pick[:7]:
        try:
            r = scrapingant(bd.search_url(*trip))
        except Exception as e:
            print("  連線錯誤", type(e).__name__); continue
        n = len(bd.parse(r.text)) if r.status_code == 200 else 0
        print(f"  {trip[0]}-{trip[1]}：HTTP {r.status_code}，畫面上 {n} 個行程；ds:1 {ds1(r.text)}；{bd.page_hint(r.text)[:60]}")
    print("二、高雄⇄大阪 2/1～2/4 的價格，依限定方式（ZenRows）")
    t = ("KHH", "KIX", "2027-02-01", "2027-02-04")
    for label, url in (("q=（現在的寫法）", bd.search_url(*t)), ("tfs 不限轉機", tfs_url(*t, (False, False))),
                       ("tfs 只限去程直飛", tfs_url(*t, (True, False))), ("tfs 去回都直飛", tfs_url(*t, (True, True)))):
        got, note = once(zenrows, url, t)
        print(f"  {label}：直飛最低 {f'{got:,.0f}' if got else '✗'}（{note}）")


if __name__ == "__main__":
    sys.exit(main())
