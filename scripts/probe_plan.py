"""一次性：用正式資料庫的副本和真的 API 跑一輪新的巡檢排程。不 commit 資料。"""
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd, gap_fill, jetstar_calendar, official_fares, seasonal, sweep_plan, tigerair_calendar   # noqa: E402
from farehunter.models import Offer             # noqa: E402
from farehunter.storage import Store            # noqa: E402

logging.basicConfig(level=logging.INFO, format="  log %(message)s")
print("SQLite", sqlite3.sqlite_version, "Python", sys.version.split()[0])
d = tempfile.mkdtemp()
shutil.copy("prices.db", d)
shutil.copytree("archive", d + "/archive")
st, now = Store(d + "/prices.db"), datetime.now(timezone.utc)
cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
merged = [{**cfg["defaults"], **r} for r in cfg["routes"]]
routes = [(r["origin"], r["destination"]) for r in merged]
tiger, _ = tigerair_calendar.collect(st, now, routes)
jet, js = jetstar_calendar.collect(routes, now)
legs = official_fares.estimate(tiger, jet)
caps = {(r["origin"], r["destination"]): r["absolute_threshold"] * 1.25 for r in merged}
hints = official_fares.hints(legs, routes, now, caps, limit=2 * official_fares.PER_ROUTE)
cands = [Offer(o, x, dep, ret, p, "TWD", car, 0, "") for o, x, dep, ret, p, car in st.conn.execute(
    """SELECT origin, destination, depart_date, return_date, MIN(price), carriers FROM observations
       WHERE source='aviasales' AND fare_class='any' AND stops=0 AND return_date IS NOT NULL
         AND observed_at >= datetime('now','-26 hours') AND julianday(return_date)-julianday(depart_date) BETWEEN 2 AND 10
       GROUP BY 1,2,3,4""")]
t = time.time()
v = bd.Verifier(st, now, allowance=4)
v.hint_caps, v.official_hints = caps, hints
v.plan = sweep_plan.SweepPlan(st, now, legs=legs, limits=sweep_plan.Limits(st, now, merged))
v.filler = gap_fill.GapPicker(st, now, routes, rule=seasonal.rule_from(cfg["defaults"]), legs=legs)
by = {}
for o, x in routes:
    c = [(a.depart_date, a.return_date, a.carriers, a.price) for a in sorted(cands, key=lambda a: a.price) if (a.origin, a.destination) == (o, x)]
    q = v.plan.queue(o, x, c, official=hints.get((o, x), ())[:official_fares.PER_ROUTE])
    n = {}
    for dep, ret, _ in q:
        n[v.plan.why[(o, x, dep, ret)]] = n.get(v.plan.why[(o, x, dep, ret)], 0) + 1
    print(f"{o}-{x} 該查 {len(q)} 趟 {n}；最前面 {[(a[5:], b[5:], v.plan.why[(o, x, a, b)]) for a, b, _ in q[:4]]}")
print(f"排隊 {time.time() - t:.1f} 秒")
v.sweep(cands, routes)
print("本輪", {k: v.stats[k] for k in ("requests", "ok", "errors", "recorded", "no_direct", "why")}, "；下一個要補的", v.filler.next_trip(), "缺口", v.filler.gap_days)
for r in st.conn.execute("SELECT origin||'-'||destination, depart_date, return_date, price, carriers FROM observations WHERE observed_at=? AND fare_class='any'", (now.isoformat(timespec="seconds"),)):
    print("  查到", tuple(r))
