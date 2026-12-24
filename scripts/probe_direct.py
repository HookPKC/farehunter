"""一次性探測：直飛價改成「去回都直飛」之前，確認還不確定的幾件事。只讀不寫；不印金鑰與網址。

A. Aviasales 快取：direct=true 時回程會不會有轉機（return_transfers）
B. tfs 網址的價格 vs SerpAPI（stops=1）同一趟 30 小時內的價格
C. 那天沒有直飛 vs 頁面失敗：ds:1 資料區塊長得有沒有不一樣
D. Scrape.do 的 stops 參數有沒有用
E. google-flights2 有沒有直飛篩選；選了去程之後的回程清單
"""
import base64
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd     # noqa: E402

ROUTES = [("KHH", "NRT"), ("KHH", "KIX"), ("KHH", "CTS"), ("KHH", "FUK"), ("KHH", "OKA"), ("KHH", "NGO"),
          ("TPE", "NRT"), ("TPE", "KIX")]


def tfs_url(o, d, dep, ret, nonstop=True):
    def seg(a, b, day):
        body = b"\x12\x0a" + day.encode() + (b"\x28\x00" if nonstop else b"")
        body += b"\x6a\x07\x08\x01\x12\x03" + a.encode() + b"\x72\x07\x08\x01\x12\x03" + b.encode()
        return b"\x1a" + bytes([len(body)]) + body
    raw = b"\x08\x1c\x10\x02" + seg(o, d, dep) + seg(d, o, ret) + b"\x40\x01\x48\x01\x70\x01\x98\x01\x01"
    t = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"https://www.google.com/travel/flights?tfs={t}&curr=TWD&hl=en&gl=tw"


def brightdata(url):
    return requests.post("https://api.brightdata.com/request", timeout=(10, 60),
                         headers={"Authorization": f"Bearer {os.environ['BRIGHTDATA_API_KEY']}"},
                         json={"zone": os.environ.get("BRIGHTDATA_ZONE") or "mcp_unlocker", "url": url, "format": "raw"})


def scrapingant(url):
    return requests.get("https://api.scrapingant.com/v2/general", timeout=(10, 60),
                        headers={"x-api-key": os.environ["SCRAPINGANT_API_KEY"]},
                        params={"url": url, "browser": "true", "proxy_country": "US"})


def zenrows(url):
    return requests.get("https://api.zenrows.com/v1/", timeout=(10, 60),
                        params={"apikey": os.environ["ZENROWS_API_KEY"], "url": url,
                                "premium_proxy": "true", "proxy_country": "us"})


def shape(x, depth=0):
    """一個值的形狀：型別與長度，不印內容。"""
    if x is None:
        return "·"
    if isinstance(x, list):
        if depth >= 2 or not x:
            return f"L{len(x)}"
        return "[" + ",".join(shape(v, depth + 1) for v in x[:12]) + (f",…{len(x)}" if len(x) > 12 else "") + "]"
    if isinstance(x, dict):
        return f"D{len(x)}"
    if isinstance(x, str):
        return f"s{len(x)}"
    return str(x) if isinstance(x, (bool, int)) and abs(x) < 1000 else type(x).__name__[0]


def summary(page):
    title = re.search(r"<title[^>]*>([^<]*)", page)
    out = [f"{len(page):,} 字", f"標題「{(title.group(1) if title else '')[:44]}」", f"行程 {len(bd.parse(page))}"]
    keys = {}
    for m in re.finditer(r"AF_initDataCallback\((\{.*?\})\);", page, re.S):
        b = m.group(1)
        k = re.search(r"key:\s*'([^']+)'", b)
        d = re.search(r"data:(.*?), sideChannel", b, re.S)
        if k:
            keys[k.group(1)] = d.group(1) if d else ""
    out.append("ds " + " ".join(f"{k}={len(v)}" for k, v in sorted(keys.items())))
    raw = keys.get("ds:1")
    if raw:
        if "ErrorResponse" in raw:
            out.append("ds:1 ErrorResponse")
        try:
            out.append("ds:1 " + shape(json.loads(raw))[:420])
        except ValueError:
            out.append("ds:1 看不懂 " + raw[:80])
    low = page.lower()
    words = ["no options", "no flights", "no results", "nonstop only", "no nonstop", "didn", "try ", "aren", "not available",
             "sold out", "change your", "best departing", "top departing", "departing flights", "price graph", "track prices"]
    out.append("字 " + "/".join(w for w in words if w in low))
    return "｜".join(out)


def fetch(call, url):
    t = time.monotonic()
    try:
        r = call(url)
    except Exception as e:
        return None, f"連線錯誤 {type(e).__name__}"
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    return r.text, f"{time.monotonic() - t:.0f} 秒"


def main():
    """確定有直飛的行程，重複抓；只看「一個航班都沒有」的頁面長怎樣（會不會跟「那天沒直飛」混淆）。"""
    con = sqlite3.connect("file:prices.db?mode=ro", uri=True)
    rows = con.execute("""SELECT origin, destination, depart_date, return_date, COUNT(*) n FROM observations
        WHERE source='google' AND fare_class='any' AND provider IN ('serpapi') AND observed_at >= datetime('now','-12 days')
          AND depart_date >= date('now','+3 day') GROUP BY 1,2,3,4 ORDER BY 3""").fetchall()
    trips = [r[:4] for r in rows][:12]
    print(f"有直飛的行程 {len(trips)} 趟")

    def one(p):
        name, call, t = p
        page, note = fetch(call, tfs_url(*t))
        if page is None:
            return name, note, None
        n = len(bd.parse(page))
        title = (re.search(r"<title[^>]*>([^<]*)", page) or [None, ""])[1][:40]
        return name, "有航班" if n else title, None if n else f"  [{name}] {t[0]}-{t[1]} {t[2][5:]}~{t[3][5:]} {summary(page)}"
    jobs = [("BD", brightdata, t) for t in trips * 3] + [("Zen", zenrows, t) for t in trips[:6]]
    ant = [("Ant", scrapingant, t) for t in trips[:10]]
    with ThreadPoolExecutor(8) as ex, ThreadPoolExecutor(1) as solo:
        res = list(ex.map(one, jobs)) if False else None
        a, b = [ex.submit(one, j) for j in jobs], [solo.submit(one, j) for j in ant]
        res = [f.result() for f in a + b]
    for (name, kind), n in sorted(Counter((r[0], r[1]) for r in res).items()):
        print(f"  {name}：{kind} × {n}")
    for r in res:
        if r[2] and "Find Cheap" not in r[2] and "Verifying" not in r[2]:
            print(r[2])


if __name__ == "__main__":
    sys.exit(main())
