"""一次性：用正式程式跑一輪新的巡檢順序（真的 Kiwi 16 次＋Bright Data 12 次）。不發通知、不 commit。"""
import logging
import os
import sys
import time
from datetime import datetime, timezone

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import (brightdata_flights as bd, gap_fill, jetstar_calendar as jc, kiwi_fares as kf, official_fares as of,    # noqa: E402
                        runner, seasonal, sweep_plan as sp, tigerair_calendar as tc)
from farehunter.storage import Store                      # noqa: E402

logging.basicConfig(level=logging.INFO, format="LOG %(message)s")
logging.getLogger("urllib3").setLevel(logging.WARNING)
st, now = Store("prices.db"), datetime.now(timezone.utc).replace(microsecond=0)
cfg = yaml.safe_load(open("config.yaml"))
routes = [(r["origin"], r["destination"]) for r in cfg["routes"]]
merged = [{**cfg["defaults"], **r} for r in cfg["routes"]]
tiger, s1 = tc.collect(st, now, routes)
jet, s2 = jc.collect(routes, now)
t0 = time.time()
print("OUT 虎航", s1, "捷星", s2, "Kiwi", kf.collect(st, now, routes), f"{time.time() - t0:.0f} 秒", [str(w[0]) for w in kf.windows(now)])
legs = of.estimate(tiger, jet)
caps = {(r["origin"], r["destination"]): r["absolute_threshold"] * 1.25 for r in merged}
t0 = time.time()
plan = sp.SweepPlan(st, now, legs=legs, limits=sp.Limits(st, now, merged, legs))
v = bd.Verifier(st, now, allowance=12)
v.official_hints, v.hint_caps, v.plan = of.hints(legs, routes, now, caps, limit=2 * of.PER_ROUTE), caps, plan
v.filler = gap_fill.GapPicker(st, now, routes, rule=seasonal.rule_from(cfg["defaults"]), legs=legs)
for r in routes:
    q = plan.queue(*r, [], official=v.official_hints.get(r, ())[:of.PER_ROUTE])
    first = [t for t in q if (*r, *t[:2]) in plan.first]
    _, later = plan._likely(*r, v.official_hints.get(r, ())[:of.PER_ROUTE])
    print("OUT 排隊", r, f"優先 {len(first)}、其他 {len(q) - len(first)}、等早上 {len(later)}；今天同期低價已發 {seasonal.sent_today(st, *r, now)}",
          [(plan.why[(*r, *t[:2])], t[0][5:], round(plan.guess.get((*r, *t[:2]), 0))) for t in first[:4]])
print(f"OUT 排隊花 {time.time() - t0:.1f} 秒")
v.sweep([], routes)
print("OUT Bright Data", v.stats)
got = []
runner.notify = lambda o, d, s=None, **k: got.append((o, d)) or ["telegram"]
runner.channels_configured = lambda: True
runner._sweep_alerts(st, cfg, now, None, legs)
for o, d in got:
    print(f"OUT 會通知（{plan.why.get((o.origin, o.destination, o.depart_date, o.return_date))}）{o.origin}-{o.destination} {o.depart_date}~{o.return_date} {o.price:,.0f} {o.carriers}｜{d.detail[:90]}")
