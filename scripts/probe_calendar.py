"""一次性探測：透過 Bright Data／ZenRows 的 IP 查 Google Flights 內部日曆（一次 61 天的直飛來回價）。

之前的 fli 觀察期（ADR 0003）不採用，是因為 GitHub 的 IP 常被 Google 擋；格式與價格本身是對的。
只讀不寫。不印金鑰、網址與回應原文；只印狀態、天數、最低幾天與跟資料庫實價的差。
"""
import json
import os
import sqlite3
import sys
from datetime import date, timedelta
from urllib.parse import quote

import requests

URL = ("https://www.google.com/_/FlightsFrontendUi/data/travel.frontend.flights."
       "FlightsFrontendService/GetCalendarGraph?curr=TWD&hl=en-US&gl=tw")
FORM = {"content-type": "application/x-www-form-urlencoded;charset=UTF-8"}


def body(o, d, start, end, stay=(5, 5)):
    def leg(a, b, day):
        return [[[[a, 0]]], [[[b, 0]]], None, 1, None, None, day, None, None, None, None, None, None, None, 3]
    inner = [None, [None, None, 1, None, [], 1, [1, 0, 0, 0], None, None, None, None, None, None,
                    [leg(o, d, start), leg(d, o, (date.fromisoformat(start) + timedelta(days=stay[0])).isoformat())],
                    None, None, None, 1], [start, end], None, list(stay)]
    return "f.req=" + quote(json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":")), safe="")


def parse(text):
    """{(去程日, 回程日): 價格}；看不懂回 None。"""
    raw = text.encode().lstrip()
    raw = raw[4:].lstrip() if raw.startswith(b")]}'") else raw
    chunks = []
    if raw[:1].isdigit():
        i = 0
        while i < len(raw):
            j = raw.find(b"\n", i)
            if j < 0 or not raw[i:j].strip().isdigit():
                break
            n = int(raw[i:j]); chunks.append(raw[j + 1:j + n]); i = j + n
    else:
        chunks = [raw]
    for ch in chunks:
        try:
            outer = json.loads(ch.decode())
        except ValueError:
            continue
        for row in outer if isinstance(outer, list) else []:
            if isinstance(row, list) and row[:1] == ["wrb.fr"] and isinstance(row[2], str):
                items = json.loads(row[2])[-1]
                out = {}
                for it in items if isinstance(items, list) else []:
                    try:
                        out[(it[0], it[1])] = float(it[2][0][1])
                    except (IndexError, TypeError, ValueError):
                        pass
                return out
    return None


def redact(t, *keys):
    for k in keys:
        for v in {k, quote(k), quote(k, safe="")}:
            t = t.replace(v, "***") if v else t
    return t


def brightdata(b):
    key = os.environ["BRIGHTDATA_API_KEY"]
    r = requests.post("https://api.brightdata.com/request", timeout=(10, 120),
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"zone": os.environ.get("BRIGHTDATA_ZONE") or "mcp_unlocker", "url": URL, "format": "raw",
                            "method": "POST", "body": b, "headers": FORM})
    return r, key


def zenrows(b):
    key = os.environ["ZENROWS_API_KEY"]
    r = requests.post("https://api.zenrows.com/v1/", timeout=(10, 90), data=b, headers=FORM,
                      params={"apikey": key, "url": URL, "premium_proxy": "true", "proxy_country": "us",
                              "custom_headers": "true"})
    return r, key


def main():
    con = sqlite3.connect("file:prices.db?mode=ro", uri=True)
    start = date.today() + timedelta(days=20)
    jobs = [("Bright Data", brightdata, "KHH", "NRT", (5, 5)), ("Bright Data", brightdata, "KHH", "OKA", (5, 5)),
            ("Bright Data", brightdata, "TPE", "KIX", (5, 5)), ("Bright Data 住 3–7 晚", brightdata, "KHH", "NRT", (3, 7)),
            ("ZenRows", zenrows, "KHH", "NRT", (5, 5)), ("ZenRows", zenrows, "KHH", "OKA", (5, 5)),
            ("ZenRows", zenrows, "TPE", "KIX", (5, 5))]
    for name, call, o, d, stay in jobs:
        b = body(o, d, start.isoformat(), (start + timedelta(days=60)).isoformat(), stay)
        try:
            r, key = call(b)
        except (requests.RequestException, KeyError) as e:
            print(f"[{name}] {o}-{d}：失敗 {type(e).__name__}"); continue
        cost = r.headers.get("X-Request-Credits", "")
        line = f"[{name}] {o}-{d}：HTTP {r.status_code}，{len(r.content):,} bytes{f'，{cost} 點' if cost else ''}"
        got = parse(r.text) if r.status_code == 200 else None
        if got is None:
            low = r.text[:4000].lower()
            hint = "sorry 頁" if "/sorry/" in low or "unusual traffic" in low else redact(" ".join(r.text.split()), key)[:120]
            print(line, "→ 看不懂：", hint); continue
        rows = con.execute("""SELECT depart_date, return_date, MIN(price) FROM observations WHERE origin=? AND destination=?
            AND source='google' AND fare_class='any' AND stops=0 AND observed_at >= datetime('now','-3 days')
            GROUP BY depart_date, return_date""", (o, d)).fetchall()
        diffs = [got[(a, c)] / p - 1 for a, c, p in rows if (a, c) in got]
        best = sorted(got.items(), key=lambda x: x[1])[:4]
        print(line, f"→ {len(got)} 天有價；最低", "、".join(f"{a[5:]}~{c[5:]} {p:,.0f}" for (a, c), p in best),
              f"；對得上近 3 天實價 {len(diffs)} 趟，±2% 內 {sum(abs(x) <= .02 for x in diffs)}")


if __name__ == "__main__":
    sys.exit(main())
