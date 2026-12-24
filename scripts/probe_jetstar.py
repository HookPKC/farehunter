"""一次性：捷星官網票價（farecache，不用金鑰）——一次能查幾天、會不會限速、目前票價。只讀不寫。"""
import sys
import time
from datetime import date, timedelta

import requests

URL = "https://digitalapi.jetstar.com/v1/farecache/flights/batch/availability-with-fareclasses"
S = requests.Session()
S.headers.update({"Accept": "application/json", "culture": "en-AU", "Origin": "https://www.jetstar.com",
                  "Referer": "https://www.jetstar.com/au/en/home"})
T0 = date.today()


def get(o, d, a, b):
    t = time.monotonic()
    try:
        r = S.get(URL, timeout=30, params={
            "flightCount": "1", "includeSoldOut": "true", "requestType": "Original", "from": a.isoformat(),
            "end": b.isoformat(), "departures": o, "arrivals": d, "direction": "outbound", "paxCount": "1",
            "includeFees": "true"})
    except requests.RequestException as e:
        return type(e).__name__, {}, None, 0
    out, cur = {}, None
    if r.status_code == 200:
        for x in r.json() or []:
            cur = x.get("currencyCode") or cur
            for ymd, rows in (((x.get("routes") or {}).get(f"{o}{d}".lower()) or {}).get("flights") or {}).items():
                ps = [float(q["price"]) for q in rows or [] if q.get("price") and not q.get("soldOut") and not q.get("stopCount")]
                if ps:
                    out[f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"] = min(ps)
    note = "" if r.status_code == 200 else " " + r.text[:120].replace("\n", " ")
    return f"HTTP {r.status_code}{note}", out, cur, time.monotonic() - t


print("一、一次能查幾天（KHH→NRT）")
for n in (31, 62, 93, 124, 180):
    s, out, cur, dt = get("KHH", "NRT", T0 + timedelta(days=2), T0 + timedelta(days=1 + n))
    print(f"  {n} 天：{s}，有價 {len(out)} 天（{min(out, default='-')}～{max(out, default='-')}）{cur}，{dt:.1f} 秒", flush=True)
    time.sleep(1)
print("二、四條線目前票價（每次 31 天、間隔 1 秒）")
bad = 0
for o, d in (("KHH", "NRT"), ("KHH", "OKA"), ("TPE", "KIX"), ("TPE", "NRT")):
    for a, b in ((o, d), (d, o)):
        got, cur = {}, None
        for k in range(4):
            lo = T0 + timedelta(days=2 + 31 * k)
            for wait in (0, 5, 15):
                time.sleep(wait)
                s, out, c, dt = get(a, b, lo, lo + timedelta(days=30))
                if s == "HTTP 200":
                    break
                bad += 1
                print(f"  {a}-{b} 第 {k+1} 段：{s}（{dt:.1f} 秒）", flush=True)
            got.update(out); cur = c or cur
            time.sleep(1)
        print(f"GK|{a}|{b}|{cur}|" + ",".join(f"{k[2:]}:{v:.0f}" for k, v in sorted(got.items())), flush=True)
print("失敗次數", bad)
