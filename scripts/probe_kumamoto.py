"""一次性：熊本＋福岡改期（2026-12-01 使用者：朋友 3/6、3/7 不行；2/21 之後出發、住 5–7 晚、避開 3/6–3/7）。
只讀、不寫 prices.db、不 commit，查完刪除。

1. 虎航官網日曆（單程未稅）：高雄⇄熊本、高雄⇄福岡每天的價格。
2. 用日曆組出住 5–7 晚的來回與開口（熊本進福岡出、福岡進熊本出），照未稅合計排。
3. Bright Data 抓 Google Flights 來回實價：熊本週二→週二、週五→週五，加上日曆最便宜的幾組。金鑰不印。
"""
import sys
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, "src")
from farehunter import brightdata_flights as bd          # noqa: E402
from farehunter import tigerair_calendar as tw           # noqa: E402

W = "一二三四五六日"
FIRST, LAST = "2027-02-21", "2027-03-31"
NIGHTS = (5, 6, 7)


def day(s):
    return f"{s[5:]}({W[date.fromisoformat(s).weekday()]})"


def allowed(dep, ret):
    """整趟不碰 3/6、3/7。"""
    return dep >= FIRST and (ret <= "2027-03-05" or dep >= "2027-03-08") and ret <= LAST


legs = defaultdict(dict)
for st in ("KHH",):
    try:
        rows = tw.fetch(st)
    except Exception as exc:                              # noqa: BLE001
        print(f"虎航 {st}：{exc}")
        rows = []
    for r in rows:
        try:
            o, d = str(r["origin"]).upper(), str(r["destination"]).upper()
            dep = str(r["pricingDate"])[:10]
            price = float(r["pricingAmount"])
        except (KeyError, TypeError, ValueError):
            continue
        if {"KMJ", "FUK"} & {o, d} and price > 0:
            legs[(o, d)][dep] = min(price, legs[(o, d)].get(dep, price))
print("== 虎航官網日曆（單程未稅），2/21–3/31，略過 3/6、3/7 ==", sorted(legs))
for k in sorted(legs):
    sel = sorted((dep, p) for dep, p in legs[k].items()
                 if FIRST <= dep <= LAST and dep not in ("2027-03-06", "2027-03-07"))
    print(f"{k[0]}→{k[1]}：", "、".join(f"{day(dep)} {p:,.0f}" for dep, p in sel) or "（沒有）")


def combos(out_leg, back_leg):
    res = []
    for dep, p1 in legs.get(out_leg, {}).items():
        for n in NIGHTS:
            ret = (date.fromisoformat(dep) + timedelta(days=n)).isoformat()
            p2 = legs.get(back_leg, {}).get(ret)
            if p2 and allowed(dep, ret):
                res.append((p1 + p2, dep, ret, n, p1, p2))
    return sorted(res)


print("\n== 日曆組合（未稅合計；含稅大約再加 2,100～2,600）==")
plans = {"高雄⇄熊本": (("KHH", "KMJ"), ("KMJ", "KHH")), "高雄⇄福岡": (("KHH", "FUK"), ("FUK", "KHH")),
         "熊本進、福岡出": (("KHH", "KMJ"), ("FUK", "KHH")), "福岡進、熊本出": (("KHH", "FUK"), ("KMJ", "KHH"))}
cheap = {}
for name, (a, b) in plans.items():
    cs = combos(a, b)
    cheap[name] = cs
    print(f"{name}：共 {len(cs)} 組")
    for tot, dep, ret, n, p1, p2 in cs[:8]:
        print(f"  {day(dep)}–{day(ret)} {n} 晚：{tot:,.0f}（去 {p1:,.0f}＋回 {p2:,.0f}）")

trips = [("KHH", "KMJ", d, r) for d, r in (("2027-02-23", "2027-03-02"), ("2027-02-26", "2027-03-05"),
                                           ("2027-03-09", "2027-03-16"), ("2027-03-12", "2027-03-19"),
                                           ("2027-03-16", "2027-03-23"))]
for name, dest in (("高雄⇄熊本", "KMJ"), ("高雄⇄福岡", "FUK")):
    for _, dep, ret, *_ in cheap[name][:3]:
        if ("KHH", dest, dep, ret) not in trips:
            trips.append(("KHH", dest, dep, ret))
print(f"\n== Google Flights 來回實價（Bright Data，現在查，{len(trips)} 組）==")
for o, d, dep, ret in trips[:12]:
    try:
        its = bd.parse(bd.fetch(o, d, dep, ret))
    except Exception as exc:                              # noqa: BLE001
        print(f"{o}⇄{d} {day(dep)}–{day(ret)}：查詢失敗 {type(exc).__name__}")
        continue
    n = (date.fromisoformat(ret) - date.fromisoformat(dep)).days
    direct = sorted((i for i in its if i.nonstop), key=lambda i: i.price)
    other = sorted((i for i in its if not i.nonstop), key=lambda i: i.price)
    if direct:
        top = "；".join(f"{i.price:,.0f}（{'、'.join(i.airlines)}）" for i in direct[:3])
        print(f"{o}⇄{d} {day(dep)}–{day(ret)} {n} 晚：直飛 {top}")
    else:
        alt = f"{other[0].price:,.0f}（{'、'.join(other[0].airlines)}）" if other else "沒有"
        print(f"{o}⇄{d} {day(dep)}–{day(ret)} {n} 晚：沒有直飛；轉機最低 {alt}（共 {len(its)} 個行程）")
