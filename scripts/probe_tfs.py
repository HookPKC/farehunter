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


def tfs(o, d, dep, ret, nonstop=True):
    """Google Flights 網址的 tfs 參數（protobuf）：來回、1 位成人、經濟艙；nonstop＝只要直飛。"""
    def seg(a, b, day):
        body = b"\x12\x0a" + day.encode() + (b"\x28\x00" if nonstop else b"")
        body += b"\x6a\x07\x08\x01\x12\x03" + a.encode() + b"\x72\x07\x08\x01\x12\x03" + b.encode()
        return b"\x1a" + bytes([len(body)]) + body
    raw = b"\x08\x1c\x10\x02" + seg(o, d, dep) + seg(d, o, ret) + b"\x40\x01\x48\x01\x70\x01\x98\x01\x01"
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def tfs_url(o, d, dep, ret):
    return f"https://www.google.com/travel/flights?tfs={tfs(o, d, dep, ret)}&curr=TWD&hl=en&gl=tw"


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
    rows = con.execute("""SELECT origin, destination, depart_date, return_date, MIN(price) FROM observations
        WHERE source='google' AND fare_class='any' AND stops=0 AND observed_at >= datetime('now','-20 hours')
          AND depart_date >= date('now','+3 day') GROUP BY 1,2,3,4 ORDER BY origin||destination, depart_date""").fetchall()
    pick, seen = [], {}
    for r in rows:
        k = r[0] + r[1]
        if seen.get(k, 0) < 2:
            seen[k] = seen.get(k, 0) + 1; pick.append(r)
    pick.sort(key=lambda r: (rows.index(r) * 7) % 13)
    plan = [("ScrapingAnt", scrapingant, 8), ("Bright Data", brightdata, 8), ("ZenRows", zenrows, 4)]

    def job(p):
        name, call, n = p
        lines, score = [], {"q": 0, "tfs": 0}
        for i, (o, d, dep, ret, ref) in enumerate(pick[:n]):
            trip = (o, d, dep, ret)
            order = [("q", bd.search_url(*trip)), ("tfs", tfs_url(*trip))]
            got = {}
            for how, url in (order if i % 2 == 0 else order[::-1]):
                got[how], note = once(call, url, trip)
                score[how] += got[how] is not None
                lines.append(f"  [{name}][{how:3}] {o}-{d} {dep}~{ret[5:]} {f'{got[how]:,.0f}' if got[how] else '✗'}（資料庫 {ref:,.0f}）{note}")
        lines.append(f"★ {name}：q= {score['q']}/{min(n, len(pick))}，tfs= {score['tfs']}/{min(n, len(pick))}")
        return lines

    with ThreadPoolExecutor(3) as ex:
        for lines in ex.map(job, plan):
            print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
