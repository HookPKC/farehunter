"""一次性：用正式程式跑 Kiwi 線索＋Bright Data 巡檢 30 趟，看換到幾則通知。不發通知、不 commit。"""
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import (brightdata_flights as bd, jetstar_calendar as jc, kiwi_fares as kf, official_fares as of,    # noqa: E402
                        runner, sweep_plan as sp, tigerair_calendar as tc)
from farehunter.storage import Store                      # noqa: E402

logging.basicConfig(level=logging.INFO, format="LOG %(message)s")
logging.getLogger("urllib3").setLevel(logging.WARNING)
jc.HEADERS["User-Agent"] = tc.HEADERS["User-Agent"] = "fare-check/1.0"
st, now = Store("prices.db"), datetime.now(timezone.utc).replace(microsecond=0)
cfg = yaml.safe_load(open("config.yaml"))
routes = [(r["origin"], r["destination"]) for r in cfg["routes"]]
merged = [{**cfg["defaults"], **r} for r in cfg["routes"]]
tiger, s1 = tc.collect(st, now, routes)
jet, s2 = jc.collect(routes, now)
print("OUT 虎航", s1, "捷星", s2)
t0 = time.time()
for h in (3, 2, 1, 0):
    print("OUT Kiwi", kf.window(now - timedelta(hours=h))[0], kf.collect(st, now - timedelta(hours=h), routes))
print(f"OUT Kiwi 四輪共 {time.time() - t0:.0f} 秒")
legs = of.estimate(tiger, jet)
caps = {(r["origin"], r["destination"]): r["absolute_threshold"] * 1.25 for r in merged}
plan = sp.SweepPlan(st, now, legs=legs, limits=sp.Limits(st, now, merged, legs))
hints = of.hints(legs, routes, now, caps, limit=2 * of.PER_ROUTE)
for r in routes:
    likely = plan._likely(*r, hints.get(r, ())[:of.PER_ROUTE])
    print("OUT 預估會通知", r, len(likely), [(w, a[5:], b[5:], round(g)) for w, a, b, g in likely[:5]])
v = bd.Verifier(st, now, allowance=30)
v.official_hints, v.hint_caps, v.plan = hints, caps, plan
v.sweep([], routes)
print("OUT Bright Data", v.stats)
got = []
runner.notify = lambda o, d, s=None, **k: got.append((o, d, k.get("others") or [])) or ["telegram"]
runner.channels_configured = lambda: True
runner._sweep_alerts(st, cfg, now, None, legs)
for o, d, others in got:
    why = plan.why.get((o.origin, o.destination, o.depart_date, o.return_date))
    print(f"OUT 通知（{why}）{o.origin}-{o.destination} {o.depart_date}~{o.return_date} {o.price:,.0f} {o.carriers}｜{d.detail}｜其他 {len(others)}")
