"""一次性：捷星官網接受哪種不含專案名稱的識別字串。每種只問一次。"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import jetstar_calendar as jc           # noqa: E402

a, b = (date.today() + timedelta(days=2)).isoformat(), (date.today() + timedelta(days=60)).isoformat()


def ask(ua):
    h = {k: v for k, v in jc.HEADERS.items() if k != "User-Agent"}
    if ua is not None:
        h["User-Agent"] = ua
    t = time.time()
    try:
        r = requests.get(jc.API_URL, headers=h, timeout=(10, 20), params={
            "flightCount": "1", "includeSoldOut": "true", "requestType": "Original", "from": a, "end": b, "departures": "TPE",
            "arrivals": "KIX", "direction": "outbound", "paxCount": "1", "includeFees": "true"})
        n = len(jc.parse(r.json(), "TPE", "KIX")) if r.status_code == 200 else r.status_code
        return f"OUT {ua!r}：{n} 天（{time.time() - t:.1f} 秒）"
    except Exception as e:
        return f"OUT {ua!r}：{type(e).__name__}（{time.time() - t:.1f} 秒）"


with ThreadPoolExecutor(3) as ex:
    for x in ex.map(ask, ["fare-check (+github actions; 8 requests/hour)", "fare-check/1.0", "fare calendar (8 requests/hour)",
                          "Mozilla/5.0 (compatible; fare-check/1.0)", None, "fare-check"]):
        print(x)
