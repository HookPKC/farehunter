"""一次性：Picker 是只有 KHH→NGO 那段壞了還是整個壞了；Scrape.do 的 502 恢復了沒。只讀不寫，不印金鑰。"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import gflights2_flights as g2, scrapedo_flights as sd     # noqa: E402

PICK = [("KHH", "NGO", "2026-12-29", "2027-02-28"), ("KHH", "FUK", "2026-12-29", "2027-02-28"),
        ("KHH", "OKA", "2027-03-01", "2027-05-01"), ("KHH", "NGO", "2027-03-01", "2027-05-01"),
        ("KHH", "NGO", "2027-01-20", "2027-02-28")]
SCRAPE = [("TPE", "NRT", "2027-01-27", "2027-02-01"), ("KHH", "NRT", "2027-02-09", "2027-02-14"),
          ("KHH", "KIX", "2027-02-01", "2027-02-04")]


def clean(e):
    t = f"{type(e).__name__}: {e}"
    for k in ("RAPIDAPI_KEY", "SCRAPEDO_KEY"):
        if os.environ.get(k):
            t = t.replace(os.environ[k], "***")
    return t[:220]


def picker():
    out = []
    for o, d, a, b in PICK:                       # 一次一個，免費方案有每秒上限
        t = time.time()
        try:
            rows = g2.fetch_picker(o, d, a, b, nights=5)
            out.append(f"  Picker {o}→{d} {a}~{b}：{len(rows)} 天，最低 {min((r[2] for r in rows), default=0):,.0f}（{time.time() - t:.0f} 秒）")
        except Exception as e:
            out.append(f"  Picker {o}→{d} {a}~{b}：失敗 {clean(e)}（{time.time() - t:.0f} 秒）")
        time.sleep(1.5)
    return "\n".join(out)


def scrape(q):
    t = time.time()
    try:
        x = sd.parse_cheapest_direct(sd.search_flights(*q), *q)
        return f"  Scrape.do {q[0]}→{q[1]} {q[2]}~{q[3]}：{x.price if x else '沒有直飛'} {x.carriers if x else ''}（{time.time() - t:.0f} 秒）"
    except Exception as e:
        return f"  Scrape.do {q[0]}→{q[1]} {q[2]}~{q[3]}：失敗 {clean(e)}（{time.time() - t:.0f} 秒）"


with ThreadPoolExecutor(4) as ex:
    jobs = [ex.submit(picker)] + [ex.submit(scrape, q) for q in SCRAPE]
    for j in jobs:
        print(j.result(), flush=True)
