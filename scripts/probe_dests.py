"""一次性：高雄、台北直飛日本各機場，未來四個月住 3–7 晚最便宜多少（Kiwi，一個一個問）。唯讀。"""
import os
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import kiwi_fares as kf           # noqa: E402

a = date.today() + timedelta(days=7)
b = a + timedelta(days=119)
TPE = "HND NGO FUK CTS OKA SDJ KOJ KMJ HIJ OKJ TAK MYJ KMQ KIJ HKD AOJ AXT HNA FKS IBR ISG SHI OIT KMI HSG TKS KCZ UKB NGS YGJ".split()
KHH = "HND KMJ UKB SDJ KOJ HIJ OKJ TAK MYJ KMQ HKD ISG IBR HSG KMI OIT".split()
t0 = time.time()
for o, dests in (("KHH", KHH), ("TPE", TPE)):
    for d in dests:
        try:
            raw = kf.fetch(o, d, a, b)
            trips = sorted(kf.parse(raw, a, b), key=lambda t: t[2])
            who = {(i["outbound"]["departureTime"][:10], i["inbound"]["departureTime"][:10]): i["outbound"]["segments"][0].get("carrier") for i in raw}
        except Exception as e:
            print(f"OUT {o}-{d} {type(e).__name__}: {str(e)[:100]}")
            time.sleep(kf.PAUSE_S)
            continue
        if trips:
            dep, ret, p = trips[0]
            print(f"OUT {o}-{d} 最低 {p:,.0f}（{dep}~{ret[5:]} {who.get((dep, ret))}）；第 5 便宜 {trips[min(4, len(trips) - 1)][2]:,.0f}；出發月份 {sorted({t[0][:7] for t in trips})}")
        else:
            print(f"OUT {o}-{d} 沒有")
        time.sleep(kf.PAUSE_S)
print(f"OUT {len(KHH) + len(TPE)} 次、{time.time() - t0:.0f} 秒")
