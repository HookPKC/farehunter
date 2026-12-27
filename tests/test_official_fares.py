"""官網票價合併（official_fares）與兩個巡檢的排序。零真實 API。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import chocodata_flights as cd                      # noqa: E402
from farehunter import official_fares as of                         # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 12, 25, 6, 17, tzinfo=timezone.utc)
ROUTES = [("KHH", "OKA"), ("TPE", "NRT")]


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _store(tmp_path):
    return Store(str(tmp_path / "prices.db"))


def _page(price="9,000", airline="Tigerair Taiwan", nonstop=True):
    stop = "Nonstop flight" if nonstop else "1 stop flight"
    return (f'<html><li aria-label="From {price} New Taiwan dollars round trip total. {stop} '
            f'with {airline}. Leaves Kaohsiung at 6:50 AM."></li></html>')


# ---- 兩家換成同一把尺 ----------------------------------------------------------------

def test_estimate_puts_both_airlines_on_the_same_scale_and_keeps_the_cheaper():
    """虎航未稅、捷星含稅，直接比會以為虎航一定便宜。"""
    tiger = {("KHH", "OKA", _d(10)): 1500.0, ("KHH", "OKA", _d(11)): 1500.0}
    jet = {("KHH", "OKA", _d(10)): 2600.0, ("KHH", "OKA", _d(11)): 2700.0, ("OKA", "KHH", _d(15)): 2500.0}
    got = of.estimate(tiger, jet)
    assert got[("KHH", "OKA", _d(10))] == pytest.approx(2704)      # 捷星 2,600×1.04 < 虎航 1,500＋1,250
    assert got[("KHH", "OKA", _d(11))] == 2750                     # 虎航 2,750 < 捷星 2,808
    assert got[("OKA", "KHH", _d(15))] == pytest.approx(2600)      # 只有一家有飛
    assert of.estimate(tiger, {}) == {k: 2750 for k in tiger} and of.estimate({}, {}) == {}


def test_a_trip_can_go_out_with_one_airline_and_back_with_the_other():
    legs = of.estimate({("KHH", "NRT", _d(20)): 1000.0}, {("NRT", "KHH", _d(25)): 3000.0})
    assert of.pairs(legs, "KHH", "NRT", earliest=_d(2)) == [(_d(20), _d(25))]


# ---- 挑線索 ------------------------------------------------------------------------

def _legs(out, back, o="KHH", d="OKA"):
    """out／back：{幾天後: 單程價}。"""
    legs = {(o, d, _d(n)): p for n, p in out.items()}
    legs.update({(d, o, _d(n)): p for n, p in back.items()})
    return legs


def test_pairs_pick_the_cheapest_combination_per_departure_day():
    legs = _legs({10: 999, 11: 3000, 12: 1500}, {13: 3000, 15: 999, 16: 999, 17: 1200})
    got = of.pairs(legs, "KHH", "OKA", earliest=_d(2), limit=3)
    # 同價時取接近 5 晚的：10 號 → 15 號（5 晚）而不是 16 號；12 號 → 16 號（4 晚）而不是 15 號（3 晚）；
    # 11 號 → 16 號（5 晚）。依加總排序：1,998、2,499、3,999
    assert got == [(_d(10), _d(15)), (_d(12), _d(16)), (_d(11), _d(16))]


def test_pairs_respect_the_stay_range_lead_time_and_cap():
    legs = _legs({1: 500, 10: 2999, 20: 2999, 30: 6000}, {4: 500, 12: 500, 18: 500, 27: 2999, 35: 500})
    cap = 5998 / of.CAP_SLACK
    got = of.pairs(legs, "KHH", "OKA", earliest=_d(2), cap=cap + 0.01)
    # 1 號太近；10 號只配得到 12 號（2 晚）或 18 號（8 晚），都不在 3–7 晚；
    # 20 號住 7 晚、27 號回：2,999＋2,999 剛好在上限的 CAP_SLACK 倍以內 → 挑；30 號：6,000＋500 超過
    assert got == [(_d(20), _d(27))]
    assert of.pairs(legs, "KHH", "OKA", earliest=_d(2), cap=cap - 1) == []


def test_hints_cover_only_routes_with_a_usable_pair():
    legs = _legs({10: 999}, {15: 999})
    got = of.hints(legs, ROUTES, NOW, {}, limit=4)
    assert got == {("KHH", "OKA"): [(_d(10), _d(15))]}


def test_put_first_moves_existing_trips_forward_keeping_their_airline():
    q = [(_d(40), _d(45), "IT"), (_d(10), _d(15), "GK"), (_d(50), _d(55), None)]
    n = of.put_first(q, [(_d(10), _d(15)), (_d(20), _d(25)), (_d(10), _d(15))])
    assert n == 2
    assert q == [(_d(10), _d(15), "GK"), (_d(20), _d(25), None),
                 (_d(40), _d(45), "IT"), (_d(50), _d(55), None)]


# ---- 巡檢的排序 --------------------------------------------------------------------

def test_bright_data_checks_official_days_first_and_writes_only_google_prices(tmp_path):
    st = _store(tmp_path)
    asked = []
    v = bd.Verifier(st, NOW, allowance=2, clock=lambda: 0.0,
                    fetcher=lambda o, d, dep, ret: asked.append((d, dep, ret)) or _page())
    v.official_hints = {("TPE", "NRT"): [(_d(30), _d(35))]}
    cache = [Offer("TPE", "NRT", _d(40), _d(45), 5500.0, "TWD", "IT", 0, "100")]
    v.sweep(cache, [("TPE", "NRT")])
    assert asked == [("NRT", _d(30), _d(35)), ("NRT", _d(40), _d(45))]
    assert v.stats["official_hinted"] == 1
    rows = st.conn.execute("SELECT price, source FROM observations").fetchall()
    assert [tuple(r) for r in rows] == [(9000.0, "google")] * 2         # 寫的是查到的直飛實價


def test_an_official_day_without_a_direct_flight_leaves_no_price(tmp_path):
    """只要直飛：線索日查不到直飛實價 → 什麼都不寫。"""
    st = _store(tmp_path)
    v = bd.Verifier(st, NOW, allowance=1, clock=lambda: 0.0,
                    fetcher=lambda o, d, dep, ret: _page(nonstop=False))
    v.official_hints = {("KHH", "OKA"): [(_d(30), _d(35))]}
    v.sweep([], [("KHH", "OKA")])
    assert st.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0


def test_bright_data_takes_only_per_route_official_days(tmp_path):
    st = _store(tmp_path)
    asked = []
    v = bd.Verifier(st, NOW, allowance=1, clock=lambda: 0.0,
                    fetcher=lambda o, d, dep, ret: asked.append(dep) or _page())
    v.official_hints = {("TPE", "NRT"): [(_d(30 + i), _d(35 + i)) for i in range(10)]}
    v.sweep([], [("TPE", "NRT")])
    assert v.stats["official_hinted"] == of.PER_ROUTE and asked == [_d(30)]


def test_chocodata_starts_with_official_days_on_cold_routes(tmp_path):
    st = _store(tmp_path)
    asked = []
    sw = cd.ColdSweeper(st, NOW, left=1,
                        fetcher=lambda o, d, dep, ret: asked.append((d, dep)) or _page())
    sw.official_hints = {("KHH", "CTS"): [(_d(30), _d(35))]}
    sw.queues = lambda c, _q=sw.queues: {r: q for r, q in _q(c).items() if r == ("KHH", "CTS")}
    sw.sweep([])
    assert asked == [("CTS", _d(30))] and sw.stats["official_hinted"] == 1


def test_cold_routes_take_twice_as_many_official_days(tmp_path):
    """前幾名 Bright Data 這輪多半查過了，冷門線巡檢往下多拿一倍。"""
    sw = cd.ColdSweeper(_store(tmp_path), NOW, left=1, fetcher=lambda *a: _page())
    trips = [(_d(30 + i), _d(35 + i)) for i in range(3 * of.PER_ROUTE)]
    sw.official_hints = {("KHH", "CTS"): trips}
    queue = sw.queues([])[("KHH", "CTS")]
    assert [(dep, ret) for dep, ret, _ in queue[:2 * of.PER_ROUTE]] == trips[:2 * of.PER_ROUTE]
    assert sw.stats["official_hinted"] == 2 * of.PER_ROUTE
