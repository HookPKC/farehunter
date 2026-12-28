"""一次性：Kiwi 問更勤（同樣日期四、五小時後變多少）和問更遠（第 5–10 段，約四到十個月後）各值不值得。唯讀。"""
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import (brightdata_flights as bd, jetstar_calendar as jc, kiwi_fares as kf, official_fares as of,    # noqa: E402
                        runner, sweep_plan as sp, tigerair_calendar as tc)
from farehunter.models import Offer                      # noqa: E402
from farehunter.storage import Store                      # noqa: E402

logging.disable(logging.CRITICAL)
st, now = Store("prices.db"), datetime.now(timezone.utc).replace(microsecond=0)
cfg = yaml.safe_load(open("config.yaml"))
routes = [(r["origin"], r["destination"]) for r in cfg["routes"]]
merged = [{**cfg["defaults"], **r} for r in cfg["routes"]]
legs = of.estimate(tc.collect(st, now, routes)[0], jc.collect(routes, now)[0])
stamp = now.isoformat(timespec="seconds")


def ask(x):
    (o, d), w = x
    a = now.date() + timedelta(days=kf.LEAD_DAYS + kf.WINDOW_DAYS * w)
    b = a + timedelta(days=kf.WINDOW_DAYS - 1)
    t = time.time()
    try:
        return o, d, w, a, b, kf.parse(kf.fetch(o, d, a, b), a, b), time.time() - t
    except Exception as e:
        return o, d, w, a, b, f"{type(e).__name__}: {str(e)[:120]}", time.time() - t


t0 = time.time()
with ThreadPoolExecutor(3) as ex:
    got = list(ex.map(ask, [(r, w) for r in routes for w in range(10)]))
bad = [x for x in got if isinstance(x[5], str)]
print(f"OUT 80 次查詢 {time.time() - t0:.0f} 秒，失敗 {len(bad)}：", [(x[0] + x[1], x[2], x[5]) for x in bad][:6])
for o, d, w, a, b, trips, sec in got:
    if isinstance(trips, str):
        continue
    if w < 4:
        for dep, ret, p in trips:
            print(f"K|{o}-{d}|{dep}|{ret}|{p:.0f}")
    else:
        st.record_kiwi_fares(o, d, a.isoformat(), b.isoformat(), trips, stamp)
plan = sp.SweepPlan(st, now, legs=legs, limits=sp.Limits(st, now, merged, legs))
todo = []
for r in routes:
    n = [sum(1 for x in got if (x[0], x[1]) == r and x[2] == w and not isinstance(x[5], str) for _ in x[5]) for w in range(4, 10)]
    likely = [x for x in plan._likely(*r, ()) if plan.due(*r, x[1], x[2], None, sp.WAIT)]
    print(f"OUT {r[0]}-{r[1]} 第 5–10 段各回幾趟 {n}；預估會通知、還沒查過的 {len(likely)}：", [(a, b[5:], round(g)) for _, a, b, g in likely[:4]])
    todo += [(r, x) for x in likely[:3]]


def verify(x):
    (o, d), (_, dep, ret, guess) = x
    for _ in range(2):
        try:
            its = [i for i in bd.parse(bd.fetch(o, d, dep, ret)) if i.nonstop]
        except Exception:
            continue
        if its:
            m = min(its, key=lambda i: i.price)
            return o, d, dep, ret, guess, m.price, m.carriers or "IT"
    return o, d, dep, ret, guess, None, None


with ThreadPoolExecutor(5) as ex:
    res = list(ex.map(verify, todo[:18]))
later = (now + timedelta(minutes=1)).replace(microsecond=0)
for o, d, dep, ret, guess, price, car in res:
    lim = plan.limits
    print(f"OUT 核對 {o}-{d} {dep}~{ret[5:]} 預估 {guess:,.0f} → Google", "失敗" if price is None else f"{price:,.0f} {car}（門檻的 {lim.ratio(o, d, dep, price):.2f} 倍）")
    if price:
        st.record(Offer(o, d, dep, ret, price, "TWD", car, 0, "", source="google", provider="brightdata"), observed_at=later.isoformat(timespec="seconds"))
sent = []
runner.notify = lambda o, v, s=None, **k: sent.append((o, v)) or ["telegram"]
runner.channels_configured = lambda: True
runner._sweep_alerts(st, cfg, later, None, legs)
for o, v in sent:
    print(f"OUT 會通知 {o.origin}-{o.destination} {o.depart_date}~{o.return_date} {o.price:,.0f} {o.carriers}｜{v.detail[:80]}")
