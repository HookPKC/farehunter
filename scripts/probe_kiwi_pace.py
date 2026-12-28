"""一次性：照正式速度（一個接一個、間隔 0.5 秒）問 Kiwi 第 5–10 段，每 6 次穿插一個已知有資料的對照，看幾次之後開始回空。
再把預估會通知的拿去 Google 核對。唯讀，不發通知。"""
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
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
stamp = now.isoformat(timespec="seconds")


class Keep:
    last = None

    def post(self, *a, **k):
        Keep.last = requests.post(*a, **k)
        return Keep.last


def span(w):
    a = now.date() + timedelta(days=kf.LEAD_DAYS + kf.WINDOW_DAYS * w)
    return a, a + timedelta(days=kf.WINDOW_DAYS - 1)


t0, asked, shown = time.time(), 0, 0


def ask(o, d, w):
    global asked, shown
    asked += 1
    a, b = span(w)
    try:
        raw = kf.fetch(o, d, a, b, session=Keep())
        n, trips = len(raw), kf.parse(raw, a, b)
    except Exception as e:
        n, trips = f"{type(e).__name__}: {str(e)[:100]}", []
    if n == 0 and shown < 2:
        shown += 1
        r = Keep.last
        print("OUT 空回應長相", {k: v for k, v in r.headers.items() if re.search("rate|limit|retry|cache|age|server", k, re.I)},
              re.sub(r"\s+", " ", r.text)[:700])
    time.sleep(kf.PAUSE_S)
    return n, trips, a, b


counts, controls = {}, []
for w in range(4, 10):
    for i, (o, d) in enumerate(routes):
        if (w * 8 + i) % 6 == 0:
            n, *_ = ask("TPE", "KIX", 0)
            controls.append((asked, round(time.time() - t0), n))
        n, trips, a, b = ask(o, d, w)
        counts[(o + "-" + d, w)] = n
        if trips:
            st.record_kiwi_fares(o, d, a.isoformat(), b.isoformat(), trips, stamp)
print(f"OUT 共 {asked} 次、{time.time() - t0:.0f} 秒；對照（第幾次、第幾秒、回幾筆）", controls)
for o, d in routes:
    print("OUT 第 5–10 段回幾筆", o + "-" + d, [counts[(o + "-" + d, w)] for w in range(4, 10)])
if any(n == 0 for *_, n in controls):
    for wait in (20, 20, 20):
        time.sleep(wait)
        print("OUT 停", wait, "秒後再問對照：", ask("TPE", "KIX", 0)[0])

legs = of.estimate(tc.collect(st, now, routes)[0], jc.collect(routes, now)[0])
plan = sp.SweepPlan(st, now, legs=legs, limits=sp.Limits(st, now, merged, legs))
todo = []
for r in routes:
    likely = [x for x in plan._likely(*r, ()) if plan.due(*r, x[1], x[2], None, sp.WAIT)]
    print(f"OUT {r[0]}-{r[1]} 四個月後、預估會通知、還沒查過的 {len(likely)}：", [(a, b[5:], round(g)) for _, a, b, g in likely[:4]])
    todo += [(i, r, x) for i, x in enumerate(likely[:4])]
todo = [(r, x) for _, r, x in sorted(todo, key=lambda t: t[0])][:14]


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
    res = list(ex.map(verify, todo))
later = now + timedelta(minutes=1)
for o, d, dep, ret, guess, price, car in res:
    print(f"OUT 核對 {o}-{d} {dep}~{ret[5:]} 預估 {guess:,.0f} → Google", "失敗" if price is None else f"{price:,.0f} {car}（門檻的 {plan.limits.ratio(o, d, dep, price):.2f} 倍）")
    if price:
        st.record(Offer(o, d, dep, ret, price, "TWD", car, 0, "", source="google", provider="brightdata"), observed_at=later.isoformat(timespec="seconds"))
sent = []
runner.notify = lambda o, v, s=None, **k: sent.append((o, v)) or ["telegram"]
runner.channels_configured = lambda: True
runner._sweep_alerts(st, cfg, later, None, legs)
for o, v in sent:
    print(f"OUT 會通知 {o.origin}-{o.destination} {o.depart_date}~{o.return_date} {o.price:,.0f} {o.carriers}｜{v.detail[:80]}")
