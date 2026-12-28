"""一次性：Kiwi 指定傳統航空，找各線未來四個月最便宜的日子，挑 14 趟到 Google 核對。唯讀，不發通知。"""
import json
import os
import re
import sqlite3
import statistics as St
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import requests
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd, kiwi_fares as kf           # noqa: E402

FULL = ["CI", "BR", "JX", "JL", "NH", "CX", "AE", "B7"]
D = date.fromisoformat


def rpc(method, params):
    r = requests.post(kf.URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=kf.HEADERS, timeout=(10, 30))
    t = r.text.strip()
    if not t.startswith("{"):
        t = "\n".join(x[5:].strip() for x in t.splitlines() if x.startswith("data:"))
    return json.loads(t)


tools = rpc("tools/list", {})["result"]["tools"]
props = next(t for t in tools if t["name"] == kf.TOOL)["inputSchema"]["properties"]
for k in ("select_airlines", "exclude_airlines", "price_to", "limit", "sort"):
    print("OUT 參數", k, json.dumps(props.get(k), ensure_ascii=False)[:300])
kind = json.dumps(props.get("select_airlines") or {})
airlines = FULL if '"array"' in kind else ",".join(FULL)


def ask(o, d, first, last):
    a = {"flyFrom": o, "flyTo": d, "departureDate": first.strftime("%d/%m/%Y"), "departureDateTo": last.strftime("%d/%m/%Y"),
         "nights_in_dst_from": 3, "nights_in_dst_to": 7, "max_sector_stopovers": 0, "adults": 1, "currency": "TWD",
         "cabinClass": "M", "sort": "price", "locale": "en", "select_airlines": airlines}
    m = rpc("tools/call", {"name": kf.TOOL, "arguments": a})
    if m.get("error") or m["result"].get("isError"):
        raise RuntimeError(str(m.get("error") or m["result"].get("content"))[:200])
    f = m["result"].get("structuredContent") or json.loads(m["result"]["content"][0]["text"])
    return f["itineraries"]


db = sqlite3.connect("file:prices.db?mode=ro", uri=True)
now = datetime.now(timezone.utc)
since = (now - timedelta(days=14)).isoformat(timespec="seconds")
look = {"full": {}, "any": {}}
for fc, o, d, a, b, p in db.execute("""select fare_class, origin, destination, depart_date, return_date, price from observations where source='google' and stops=0
      and return_date is not null and observed_at>=? order by observed_at""", (since,)):
    if fc in look and 3 <= (D(b) - D(a)).days <= 7:
        look[fc].setdefault((o, d), {})[(a, b)] = p


def usual(fc, r, dep):
    v = [p for (a, _), p in look[fc].get(r, {}).items() if abs((D(a) - D(dep)).days) <= 14]
    return St.median(v) if len(v) >= 10 else None


routes = [(r["origin"], r["destination"]) for r in yaml.safe_load(open("config.yaml"))["routes"]]
t0, cand, empty, n = time.time(), {}, 0, 0
for w in range(4):
    first = date.today() + timedelta(days=3 + 30 * w)
    last = first + timedelta(days=29)
    for r in routes:
        n += 1
        try:
            its = ask(*r, first, last)
        except Exception as e:
            print("OUT 失敗", r, w, type(e).__name__, str(e)[:160])
            its = []
        got = {}
        for it in its:
            dep, ret = it["outbound"]["departureTime"][:10], it["inbound"]["departureTime"][:10]
            who = {s.get("carrier") for leg in ("outbound", "inbound") for s in it[leg]["segments"]}
            if (it["outbound"]["stops"], it["inbound"]["stops"]) != (0, 0) or not str(it["priceFormatted"]).endswith("TWD") or not 3 <= (D(ret) - D(dep)).days <= 7:
                continue
            got.setdefault((dep, ret), (float(it["price"]), "+".join(sorted(who))))
        empty += not got
        for k, v in got.items():
            cand[(*r, *k)] = v
        if got:
            k = min(got, key=lambda k: got[k][0])
            f, y = usual("full", r, k[0]), usual("any", r, k[0])
            print(f"OUT {r[0]}-{r[1]} 第 {w + 1} 段 {len(got)} 趟，最低 {got[k][0]:,.0f} {got[k][1]} {k[0][2:]}~{k[1][5:]}｜傳統同期平常 {f and round(f)}、全部同期平常 {y and round(y)}")
        time.sleep(kf.PAUSE_S)
print(f"OUT {n} 次、{time.time() - t0:.0f} 秒、空的 {empty}；航空公司", {a: sum(a in v[1] for v in cand.values()) for a in FULL + ["IT", "MM", "TR", "GK"]})
rank = []
for (o, d, dep, ret), (p, who) in cand.items():
    f, y = usual("full", (o, d), dep), usual("any", (o, d), dep)
    if f:
        rank.append((p / f, o, d, dep, ret, p, who, f, y))
rank.sort()
pick, seen = [], {}
for x in rank:
    r = (x[1], x[2])
    if seen.get(r, 0) < 2 and not any(q[1:4] == x[1:4] for q in pick):
        seen[r] = seen.get(r, 0) + 1
        pick.append(x)


def verify(x):
    _, o, d, dep, ret, *_ = x
    for _ in range(2):
        try:
            its = bd.read_page(bd.fetch(o, d, dep, ret))
        except Exception:
            continue
        if its is None:
            continue
        offers, _ = bd.select(o, d, dep, ret, its, None)
        return {f.fare_class: (f.price, f.carriers) for f in offers}
    return None


with ThreadPoolExecutor(5) as ex:
    res = list(ex.map(verify, pick[:14]))
for (q, o, d, dep, ret, p, who, f, y), g in zip(pick, res):
    full = (g or {}).get("full")
    print(f"OUT 核對 {o}-{d} {dep[2:]}~{ret[5:]} Kiwi {p:,.0f} {who} → Google 傳統", "頁面失敗" if g is None else "沒有" if not full else f"{full[0]:,.0f} {full[1]}（÷Kiwi {full[0] / p:.2f}；傳統同期平常 {f:,.0f} 的 {full[0] / f:.0%}）",
          f"；同一趟全場最低 {(g or {}).get('any')}；全部同期平常 {y and round(y)}")
