"""一次性：Kiwi 官方公開的查詢服務（mcp.kiwi.com，不用金鑰）現在能不能用、直飛價準不準。唯讀，不印金鑰。"""
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd           # noqa: E402

URL, TODAY = "https://mcp.kiwi.com", date.today()
H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "User-Agent": "fare-check/1.0"}
ROUTES = ["TPE-NRT", "TPE-KIX", "KHH-NRT", "KHH-KIX", "KHH-CTS", "KHH-FUK", "KHH-OKA", "KHH-NGO"]
WINDOWS = [(3, 33), (34, 63), (64, 93), (94, 123)]


def rpc(method, params, rid):
    r = requests.post(URL, headers=H, timeout=70, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    t = r.text.strip()
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} {t[:160]}")
    if not t.startswith("{"):
        t = "\n".join(x[5:].strip() for x in t.splitlines() if x.startswith("data:"))
    m = json.loads(t)
    if m.get("error"):
        raise RuntimeError(str(m["error"])[:200])
    return m["result"]


def seg(leg):
    return [s.get("segment", s) for s in (leg.get("segments") or leg.get("sectorSegments") or []) if isinstance(s, dict)]


def search(route, win):
    o, d = route.split("-")
    f = lambda n: (TODAY + timedelta(days=n)).strftime("%d/%m/%Y")          # noqa: E731
    args = {"flyFrom": o, "flyTo": d, "departureDate": f(win[0]), "departureDateTo": f(win[1]), "nights_in_dst_from": 3, "nights_in_dst_to": 7,
            "max_sector_stopovers": 0, "adults": 1, "currency": "TWD", "sort": "price", "cabinClass": "M", "locale": "en"}
    t0 = time.time()
    for attempt in range(2):
        try:
            res = rpc("tools/call", {"name": "search-flight", "arguments": args}, 10 + win[0])
            if res.get("isError"):
                return route, win, None, str(res.get("content"))[:260], time.time() - t0
            p = res.get("structuredContent") or json.loads(next(c["text"] for c in res["content"] if c.get("type") == "text"))
            its = p if isinstance(p, list) else p.get("itineraries") or p.get("results") or []
            out = []
            for it in its:
                a, b = it.get("outbound") or {}, it.get("inbound") or it.get("return") or {}
                c = lambda g: "/".join(str((x.get("carrier") or {}).get("code") if isinstance(x.get("carrier"), dict) else x.get("carrier")) for x in seg(g))    # noqa: E731
                out.append((float(it["price"]), a.get("departureTime", "")[:16], a.get("arrivalTime", "")[:16], b.get("departureTime", "")[:16],
                            b.get("arrivalTime", "")[:16], a.get("stops"), b.get("stops"), c(a), c(b), str(it.get("priceFormatted"))))
            return route, win, out, "", time.time() - t0
        except Exception as e:
            note = f"{type(e).__name__}: {str(e)[:200]}"
    return route, win, None, note, time.time() - t0


tool = next(t for t in rpc("tools/list", {}, 2)["tools"] if t["name"] == "search-flight")
P = tool["inputSchema"]["properties"]
print("  說明", {k: {x: P[k].get(x) for x in ("enum", "anyOf", "description", "default") if P[k].get(x) is not None} for k in ("sort", "departureDateTo", "nights_in_dst_from", "max_sector_stopovers")})
db = sqlite3.connect("file:prices.db?mode=ro", uri=True)
known = {(r[0], r[1]): r[2] for r in db.execute("""select origin||'-'||destination, substr(depart_date,1,7), min(price) from observations where source='google' and fare_class='any' and stops=0 and return_date!=''
  and observed_at>=datetime('now','-7 days') and julianday(return_date)-julianday(depart_date) between 3 and 7 group by 1,2""")}
with ThreadPoolExecutor(4) as ex:
    got = list(ex.map(lambda x: search(*x), [(r, w) for r in ROUTES for w in WINDOWS]))
picks = {}
for route, win, out, note, sec in got:
    if out is None:
        print(f"  {route} {win} 失敗：{note}（{sec:.0f} 秒）")
        continue
    ok = [x for x in out if not x[5] and not x[6] and x[3]]
    for x in ok:
        print("K|" + route + "|" + "|".join(map(str, x)))
    print(f"  {route} 第 {win[0]}–{win[1]} 天：{len(out)} 筆、去回直飛 {len(ok)}，最便宜 {min((x[0] for x in ok), default=0):,.0f}，{sec:.0f} 秒")
    best = {}
    for x in ok:
        m = x[1][:7]
        if m not in best or x[0] < best[m][0]:
            best[m] = x
    for m, x in best.items():
        picks.setdefault(route, []).append((x[0] / known.get((route, m), 99999), x))


def verify(x):
    route, (_, k) = x
    o, d = route.split("-")
    a, b, err = k[1][:10], k[3][:10], ""
    for _ in range(3):
        try:
            its = [i for i in bd.parse(bd.fetch(o, d, a, b)) if i.nonstop]
        except Exception as e:
            err = type(e).__name__
            continue
        if its:
            m = min(its, key=lambda i: i.price)
            return f"V|{route}|{a}|{b}|{k[0]:.0f}|{k[7]}→{k[8]}|{m.price:.0f}|{'/'.join(m.airlines)}|{known.get((route, a[:7]), 0):.0f}"
        err = "沒有直飛或頁面失敗"
    return f"  核對 {route} {a}~{b} 失敗：{err}"


todo = [(r, x) for r, v in picks.items() for x in sorted(v)[:3]]
with ThreadPoolExecutor(6) as ex:
    for line in ex.map(verify, todo):
        print(line)
