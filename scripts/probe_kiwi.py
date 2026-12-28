"""一次性：Kiwi 官方公開的查詢服務（mcp.kiwi.com，不用金鑰）現在能不能用、直飛價準不準。唯讀，不印金鑰。"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd           # noqa: E402

URL, TODAY = "https://mcp.kiwi.com", date.today()
H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "User-Agent": "fare-check/1.0"}
ROUTES = ["TPE-NRT", "TPE-KIX", "KHH-KIX", "KHH-CTS", "KHH-FUK"]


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


def search(route, off):
    o, d = route.split("-")
    dep = TODAY + timedelta(days=off)
    args = {"flyFrom": o, "flyTo": d, "departureDate": dep.strftime("%d/%m/%Y"), "returnDate": (dep + timedelta(days=5)).strftime("%d/%m/%Y"),
            "departureDateFlexRange": 3, "returnDateFlexRange": 3, "passengers": {"adults": 1}, "curr": "TWD", "sort": "price", "cabinClass": "M", "locale": "en"}
    try:
        res = rpc("tools/call", {"name": "search-flight", "arguments": args}, 10 + off)
        if res.get("isError"):
            return route, off, None, str(res.get("content"))[:220]
        p = res.get("structuredContent") or json.loads(next(c["text"] for c in res["content"] if c.get("type") == "text"))
        its = p if isinstance(p, list) else p.get("itineraries") or p.get("results") or []
        out = []
        for it in its:
            a, b = it.get("outbound") or it.get("sector") or {}, it.get("inbound") or {}
            sa, sb = seg(a), seg(b)
            price = it.get("price")
            price = price.get("amount") if isinstance(price, dict) else price
            code = lambda s: (s.get("carrier") or {}).get("code") if isinstance(s.get("carrier"), dict) else s.get("carrier")    # noqa: E731
            t = lambda leg, s: str(leg.get("departureTime") or (s[0].get("departureTime") if s else "") or "")      # noqa: E731
            out.append((price, len(sa) or None, len(sb) or None, t(a, sa)[:16], t(b, sb)[:16], [code(x) for x in sa + sb]))
        return route, off, out, (json.dumps(its[0])[:700] if its else "空")
    except Exception as e:
        return route, off, None, f"{type(e).__name__}: {str(e)[:200]}"


init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fare-check", "version": "1.0"}}, 1)
print("  連線", init.get("serverInfo"))
tool = next(t for t in rpc("tools/list", {}, 2)["tools"] if t["name"] == "search-flight")
print("  參數", {k: (v.get("type"), v.get("maximum"), (v.get("description") or "")[:70]) for k, v in tool["inputSchema"]["properties"].items()})
with ThreadPoolExecutor(3) as ex:
    got = list(ex.map(lambda x: search(*x), [(r, o) for r in ROUTES for o in (25, 60, 95, 130)]))
shown, picks = False, {}
for route, off, out, note in got:
    if out is None:
        print(f"  {route} +{off} 失敗：{note}")
        continue
    if not shown:
        print("  範例", note)
        shown = True
    direct = []
    for p, a, b, t1, t2, cs in out:
        if a == 1 and b == 1 and p and t1 and t2:
            n = (date.fromisoformat(t2[:10]) - date.fromisoformat(t1[:10])).days
            print(f"K|{route}|{t1}|{t2}|{n}|{p:.0f}|{'/'.join(map(str, cs))}")
            if 3 <= n <= 7:
                direct.append((p, t1[:10], t2[:10], cs))
    print(f"  {route} +{off}：{len(out)} 筆，去回都直飛 {sum(1 for x in out if x[1] == 1 and x[2] == 1)}，其中 3–7 晚 {len(direct)}")
    if direct:
        picks.setdefault(route, []).append(min(direct))


def verify(x):
    route, (p, a, b, cs) = x
    o, d = route.split("-")
    for _ in range(3):
        try:
            its = [i for i in bd.parse(bd.fetch(o, d, a, b)) if i.nonstop]
        except Exception as e:
            err = type(e).__name__
            continue
        if its:
            m = min(its, key=lambda i: i.price)
            return f"V|{route}|{a}|{b}|{p:.0f}|{'/'.join(map(str, cs))}|{m.price:.0f}|{'/'.join(m.airlines)}"
        err = "沒有直飛或頁面失敗"
    return f"  核對 {route} {a}~{b} 失敗：{err}"


with ThreadPoolExecutor(5) as ex:
    for line in ex.map(verify, [(r, x) for r, v in picks.items() for x in sorted(v)[:3]]):
        print(line)
