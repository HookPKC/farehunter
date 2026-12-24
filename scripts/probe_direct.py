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


def part_a():
    out, tok = ["A. Aviasales 快取的回程轉機"], os.environ["TRAVELPAYOUTS_TOKEN"]
    months = [(date.today().replace(day=1) + timedelta(days=32 * k)).strftime("%Y-%m") for k in (1, 2)]
    for direct in ("true", "false"):
        c, ex = Counter(), []
        for o, d in ROUTES:
            for m in months:
                try:
                    r = requests.get("https://api.travelpayouts.com/aviasales/v3/prices_for_dates", timeout=30,
                                     headers={"X-Access-Token": tok},
                                     params={"origin": o, "destination": d, "departure_at": m, "one_way": "false",
                                             "direct": direct, "unique": "false", "sorting": "price", "currency": "twd",
                                             "cy": "twd", "limit": 1000, "page": 1})
                    data = r.json().get("data") or []
                except Exception as e:
                    out.append(f"  {o}-{d} {m} {type(e).__name__}")
                    continue
                for x in data:
                    c[(x.get("transfers"), x.get("return_transfers"))] += 1
                    if x.get("transfers") == 0 and x.get("return_transfers"):
                        ex.append(f"{o}-{d} {str(x.get('departure_at'))[:10]}~{str(x.get('return_at'))[:10]} {x.get('airline')} {x.get('price')}")
        out.append(f"  direct={direct}：(去程轉機, 回程轉機)＝筆數 {dict(c.most_common(8))}")
        out += [f"    去程直飛、回程轉機的例子：{e}" for e in ex[:5]]
    return out


def part_b(con):
    out = ["B. tfs vs SerpAPI（stops=1）"]
    rows = con.execute("""SELECT origin, destination, depart_date, return_date, price, carriers FROM observations
        WHERE provider='serpapi' AND fare_class='any' AND observed_at >= datetime('now','-32 hours') ORDER BY id DESC""").fetchall()
    def one(r):
        *t, ref, car = r
        for _ in range(3):
            page, note = fetch(brightdata, tfs_url(*t))
            its = bd.parse(page) if page else []
            if its:
                break
        offers, m = bd.select(*t, its, car) if its else ([], None)
        got = min((x.price for x in offers if x.fare_class == "any"), default=None)
        return (f"  {t[0]}-{t[1]} {t[2]}~{t[3][5:]}：SerpAPI {ref:,.0f}（{car}）、tfs {got and format(got, ',.0f')}"
                f"（同航空 {m and format(m.price, ',.0f')}；{len(its)} 個行程、直飛 {sum(i.nonstop for i in its)}；{note}）")
    with ThreadPoolExecutor(3) as ex:
        return out + list(ex.map(one, rows[:8]))


def part_c():
    out = ["C. 沒有直飛的日子 vs 失敗頁"]
    none = [("KHH", "NGO", "2027-01-12", "2027-01-14"), ("KHH", "NGO", "2027-01-14", "2027-01-19"),
            ("KHH", "NGO", "2027-01-21", "2027-01-26"), ("KHH", "NGO", "2027-02-02", "2027-02-04")]
    good = [("KHH", "NGO", "2027-01-20", "2027-01-25"), ("TPE", "NRT", "2027-01-20", "2027-01-25"),
            ("KHH", "NRT", "2027-01-20", "2027-01-25")]
    def lane(p):
        name, call, trips, tag = p
        lines = []
        for t in trips:
            page, note = fetch(call, tfs_url(*t))
            lines.append(f"  [{name}][{tag}] {t[0]}-{t[1]} {t[2][5:]}~{t[3][5:]} " + (summary(page) if page else note))
        return lines
    plan = [("BD", brightdata, none, "那天沒飛"), ("Zen", zenrows, none[:3], "那天沒飛"), ("BD", brightdata, good * 2, "有飛"),
            ("Ant", scrapingant, good[1:] + none[:1] + good[:1], "混合")]
    with ThreadPoolExecutor(4) as ex:
        for lines in ex.map(lane, plan):
            out += lines
    return out


def part_d(con):
    out = ["D. Scrape.do 的 stops"]
    t = ("KHH", "KIX", "2027-02-01", "2027-02-04")
    for stops in (None, 1):
        try:
            r = requests.get("https://api.scrape.do/plugin/google/flights", timeout=60,
                             params={"token": os.environ["SCRAPEDO_KEY"], "departure_id": t[0], "arrival_id": t[1],
                                     "outbound_date": t[2], "return_date": t[3], "currency": "TWD", "sort_by": 2,
                                     "hl": "zh-TW", **({"stops": stops} if stops else {})})
            p = r.json()
        except Exception as e:
            out.append(f"  stops={stops}：{type(e).__name__}")
            continue
        its = (p.get("best_flights") or []) + (p.get("other_flights") or []) or (p.get("flights") or [])
        one = [i["price"] for i in its if len(i.get("flights") or []) == 1 and i.get("price")]
        out.append(f"  stops={stops}：HTTP {r.status_code}，{len(its)} 個行程、單段 {len(one)}，單段最低 {min(one, default=None)}"
                   f"{' 訊息 ' + str(p.get('message') or p.get('error'))[:120] if r.status_code != 200 else ''}")
    return out


def part_e():
    out = ["E. google-flights2 的直飛篩選與回程清單"]
    key = os.environ["RAPIDAPI_KEY"].strip()
    h = {"X-RapidAPI-Key": key, "X-RapidAPI-Host": "google-flights2.p.rapidapi.com"}
    t = {"departure_id": "KHH", "arrival_id": "KIX", "outbound_date": "2027-02-01", "return_date": "2027-02-04",
         "travel_class": "ECONOMY", "adults": "1", "currency": "TWD", "country_code": "TW", "language_code": "en-US"}
    def get(path, params):
        r = requests.get(f"https://google-flights2.p.rapidapi.com/api/v1/{path}", params=params, headers=h, timeout=60)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}
    def rows(b):
        i = ((b.get("data") or {}).get("itineraries") or {}) if isinstance(b.get("data"), dict) else {}
        return (i.get("topFlights") or []) + (i.get("otherFlights") or [])
    try:
        s, b = get("searchFlights", {**t, "stops": "NONSTOP"})
        r = [x for x in rows(b) if isinstance(x.get("price"), (int, float))]
        one = sorted((x for x in r if len(x.get("flights") or []) == 1), key=lambda x: x["price"])
        out.append(f"  加 stops=NONSTOP：HTTP {s}，{len(r)} 個行程、單段 {len(one)}，單段最低 {one[0]['price'] if one else None}；訊息 {str(b.get('message'))[:80]}")
        if one:
            tok = one[0].get("next_token")
            out.append(f"  去程欄位：{sorted(one[0])}")
            if tok:
                s, b = get("getNextFlights", {"next_token": tok, "currency": "TWD", "country_code": "TW", "language_code": "en-US"})
                r = [x for x in rows(b) if isinstance(x.get("price"), (int, float))]
                d1 = [x["price"] for x in r if len(x.get("flights") or []) == 1]
                out.append(f"  選最便宜的去程後看回程：HTTP {s}，{len(r)} 個回程、單段 {len(d1)}；單段最低 {min(d1, default=None)}、全部最低 "
                           f"{min((x['price'] for x in r), default=None)}；訊息 {str(b.get('message'))[:80]}")
    except Exception as e:
        out.append(f"  {type(e).__name__}")
    return out


def main():
    con = sqlite3.connect("file:prices.db?mode=ro", uri=True, check_same_thread=False)
    with ThreadPoolExecutor(5) as ex:
        for f in [ex.submit(part_a), ex.submit(part_b, con), ex.submit(part_c), ex.submit(part_d, con), ex.submit(part_e)]:
            print("\n".join(f.result()), flush=True)


if __name__ == "__main__":
    sys.exit(main())
