"""一次性：用正式程式各查幾趟，寫進暫存資料庫，確認去回都直飛的抓法在真的頁面上可用。不印網址與金鑰。"""
import logging
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd, gflights2_flights as g2          # noqa: E402
from farehunter import scrapedo_flights as sd, trip_watch as tw, zenrows_flights as zr      # noqa: E402
from farehunter.storage import Store                                              # noqa: E402

NOW = datetime.now(timezone.utc)
logging.basicConfig(level=logging.INFO, format="    log %(message)s")
KIX, FUK = ("KHH", "KIX", "2027-02-01", "2027-02-04"), ("KHH", "FUK", "2027-02-09", "2027-02-14")
NGO_NO, NGO_OK = ("KHH", "NGO", "2027-01-14", "2027-01-19"), ("KHH", "NGO", "2027-01-20", "2027-01-25")
CTS_NO, NRT = ("KHH", "CTS", "2027-01-13", "2027-01-17"), ("TPE", "NRT", "2027-01-20", "2027-01-25")


def rows(st):
    return [tuple(r) for r in st.conn.execute(
        "SELECT origin||'-'||destination, substr(depart_date,6), substr(return_date,6), price, carriers, fare_class, provider "
        "FROM observations ORDER BY id")]


def lane(name, make, trips):
    st = Store(os.path.join(tempfile.mkdtemp(), "p.db"))
    v = make(st)
    for t, want in trips:
        v.check(*t, want)
    misses = [m[:2] for p in (v.provider,) for r in {t[:2] for t, _ in trips} for m in st.api_miss_trips(p, *r, "2026-12-01")]
    return [f"== {name}：{ {k: v.stats[k] for k in ('requests', 'ok', 'errors', 'no_direct', 'recorded')} }"] + \
        [f"   {r}" for r in rows(st)] + [f"   查過、沒有去回都直飛：{misses}"]


def scrapedo():
    p = sd.search_flights(*KIX)
    o = sd.parse_cheapest_direct(p, *KIX)
    return [f"== Scrape.do KHH-KIX 02/01–02/04：{o and (o.price, o.carriers)}"]


def watch():
    st, sent = Store(os.path.join(tempfile.mkdtemp(), "p.db")), []
    cfg = {"watch_trips": [dict(zip(("origin", "destination", "depart", "return"), t)) for t in (NGO_NO, NGO_OK)]}
    s = tw.run(st, cfg, NOW, sender=lambda text: sent.append(text) or True)
    return [f"== 行程追蹤：{s}；訊息 {len(sent)} 則；" + str([tuple(r) for r in st.conn.execute(
        "SELECT depart_date, price, carriers FROM trip_watch_checks")])]


jobs = [lambda: lane("Bright Data", lambda s: bd.Verifier(s, NOW, allowance=8),
                     [(t, None) for t in (KIX, FUK, NGO_NO, NGO_OK, CTS_NO, NRT)]),
        lambda: lane("ZenRows", lambda s: zr.GapSweeper(s, NOW, [("KHH", "NGO")], left=9), [(NGO_NO, None), (KIX, None), (FUK, None)]),
        lambda: lane("google-flights2", lambda s: g2.Verifier(s, NOW, allowance=2), [(KIX, None)]), scrapedo, watch]
with ThreadPoolExecutor(5) as ex:
    for f in [ex.submit(j) for j in jobs]:
        try:
            print("\n".join(f.result()), flush=True)
        except Exception as e:
            print("== 失敗", type(e).__name__, flush=True)
