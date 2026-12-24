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


def ds1_payload(page):
    for m in re.finditer(r"AF_initDataCallback\((\{.*?\})\);", page, re.S):
        b = m.group(1)
        k = re.search(r"key:\s*'([^']+)'", b)
        d = re.search(r"data:(.*?), sideChannel", b, re.S)
        if k and k.group(1) == "ds:1" and d:
            try:
                return json.loads(d.group(1))
            except ValueError:
                return None
    return None


def main():
    """沒有直飛的日子，ds:1 第 6 格與後面幾格是什麼；ScrapingAnt 抓有航班的行程會不會也空白。"""
    none = [("KHH", "NGO", "2027-01-14", "2027-01-19"), ("KHH", "NGO", "2027-02-02", "2027-02-04"),
            ("KHH", "CTS", "2027-01-13", "2027-01-17"), ("KHH", "FUK", "2027-04-25", "2027-04-27")]
    good = [("KHH", "FUK", "2027-01-08", "2027-01-13"), ("TPE", "NRT", "2027-01-20", "2027-01-25"),
            ("KHH", "NRT", "2027-01-20", "2027-01-25"), ("KHH", "NGO", "2027-01-20", "2027-01-25"),
            ("KHH", "OKA", "2027-01-14", "2027-01-22")]

    def bdlane(t):
        for _ in range(3):
            page, note = fetch(brightdata, tfs_url(*t))
            pay = ds1_payload(page) if page else None
            if pay and len(pay) > 7:
                n = len(bd.parse(page))
                tail = {k: shape(v) for k, v in enumerate(pay) if k > 7 and v is not None}
                return (f"  {t[0]}-{t[1]} {t[2][5:]}~{t[3][5:]}：行程 {n}；[2] {shape(pay[2])} [3] {shape(pay[3])}；"
                        f"[6]＝{json.dumps(pay[6], ensure_ascii=False)[:420]}；其他 {str(tail)[:260]}")
        return f"  {t[0]}-{t[1]} {t[2][5:]}：三次都沒拿到（{note}）"

    def antlane():
        out = []
        for t in good:
            page, note = fetch(scrapingant, tfs_url(*t))
            pay = ds1_payload(page) if page else None
            out.append(f"  [Ant] {t[0]}-{t[1]} {t[2][5:]}：" + (f"行程 {len(bd.parse(page))}；ds:1 {shape(pay)[:200]}；" + summary(page)[:120] if page else note))
        return out
    with ThreadPoolExecutor(6) as ex:
        a = [ex.submit(bdlane, t) for t in none + good[:2]]
        b = ex.submit(antlane)
        print("\n".join(f.result() for f in a))
        print("\n".join(b.result()))


if __name__ == "__main__":
    sys.exit(main())
