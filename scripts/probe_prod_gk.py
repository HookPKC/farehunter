"""一次性：用正式程式抓捷星與虎航官網，看線索。只讀不寫（虎航的變化寫進暫存資料庫）。"""
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import jetstar_calendar as jc, official_fares as of, tigerair_calendar as tc     # noqa: E402
from farehunter.storage import Store                                                              # noqa: E402

logging.basicConfig(level=logging.INFO, format="  log %(message)s")
now = datetime.now(timezone.utc)
cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
routes = [(r["origin"], r["destination"]) for r in cfg["routes"]]
caps = {(r["origin"], r["destination"]): r["absolute_threshold"] * 1.25 for r in cfg["routes"]}
t = time.time()
jet, s = jc.collect(routes, now)
print(f"捷星：{s}，{time.time() - t:.0f} 秒；各方向天數", {f"{o}-{d}": sum(1 for k in jet if k[:2] == (o, d)) for o, d, _ in jet})
tiger, s2 = tc.collect(Store(os.path.join(tempfile.mkdtemp(), "p.db")), now, routes)
print("虎航：", s2)
for name, legs in (("只有虎航", of.estimate(tiger, {})), ("虎航＋捷星", of.estimate(tiger, jet))):
    h = of.hints(legs, routes, now, caps, limit=of.PER_ROUTE)
    print(name)
    for (o, d), v in h.items():
        print(f"  {o}-{d}：" + "、".join(f"{a[5:]}~{b[5:]} {legs[(o, d, a)] + legs[(d, o, b)]:,.0f}" for a, b in v))
