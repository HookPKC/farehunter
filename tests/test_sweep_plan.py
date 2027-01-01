"""巡檢多久重查、先查哪些（sweep_plan，ADR 0007）的測試。零真實 API。"""
from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import chocodata_flights as cd                      # noqa: E402
from farehunter import seasonal                                     # noqa: E402
from farehunter import sweep_plan as sp                             # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 12, 25, 6, 17, tzinfo=timezone.utc)
AT = NOW.isoformat(timespec="seconds")
OKA = ("KHH", "OKA")
ROUTE = {"origin": "KHH", "destination": "OKA", "absolute_threshold": 5000, "seasonal": True}


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _at(**ago):
    return (NOW - timedelta(**ago)).isoformat(timespec="seconds")


@pytest.fixture
def st(tmp_path):
    s = Store(str(tmp_path / "p.db"))
    yield s
    s.close()


def _saw(st, dep, ret, price, *, route=OKA, provider="brightdata", check=True, official=None, carriers="IT", **ago):
    """查到一趟的直飛實價（巡檢的供應商會同時記 api_checks）。"""
    at = _at(**(ago or {"hours": 1}))
    if check:
        st.record_api_check(provider, *route, _d(dep), _d(ret), at, official=official)
    st.record(Offer(*route, _d(dep), _d(ret), price, "TWD", carriers, 0, "", source="google", provider=provider),
              observed_at=at)


def _legs(*trips):
    """trips：(幾天後去, 幾天後回, 去回加總的估價)。"""
    out = {}
    for dep, ret, total in trips:
        out[(*OKA, _d(dep))] = out[("OKA", "KHH", _d(ret))] = total / 2
    return out


def _plan(st, *, legs=None, route=ROUTE, now=NOW):
    return sp.SweepPlan(st, now, legs=legs, limits=route and sp.Limits(st, now, [route]))


# ---- 每一趟最近查到什麼 ----------------------------------------------------------------

def test_looks_keep_the_newest_result_of_each_trip_from_any_source(st):
    _saw(st, 30, 35, 7000, days=5, official=6800)
    _saw(st, 30, 35, 6500, days=2, provider="zenrows", official=6400)
    _saw(st, 30, 35, 6300, days=2, provider="zenrows", official=6400, carriers="GK")      # 同一次的另一家航空：取便宜的
    _saw(st, 31, 36, 5900, days=1, provider="serpapi", check=False)                        # 不記 api_checks 的來源
    looks = st.trip_looks(*OKA, _at(days=14))
    assert looks[(_d(30), _d(35))][1:] == (6300, 6400)
    assert looks[(_d(31), _d(36))][1:] == (5900, None)
    assert looks[(_d(30), _d(35))][0] == pytest.approx(sp._julian(NOW) - 2, abs=1e-6)


def test_a_later_check_without_a_price_means_no_direct_flight(st):
    _saw(st, 30, 35, 7000, days=5)
    st.record_api_check("zenrows", *OKA, _d(30), _d(35), _at(days=1), official=6900)
    st.record_api_check("scrapingant", *OKA, _d(30), _d(35), _at(hours=1), parsed=False)   # 失敗的頁面不算
    at, price, official = st.trip_looks(*OKA, _at(days=14))[(_d(30), _d(35))]
    assert (price, official) == (None, 6900) and at == pytest.approx(sp._julian(NOW) - 1, abs=1e-6)


def test_looks_ignore_other_kinds_of_prices(st):
    for kw in ({"source": "aviasales"}, {"fare_class": "full"}):
        st.record(Offer(*OKA, _d(30), _d(35), 4000.0, "TWD", "IT", 0, "", **{"source": "google", **kw}), observed_at=_at(days=1))
    st.record(Offer(*OKA, _d(31), _d(36), 4000.0, "TWD", "IT", 1, "", source="google"), observed_at=_at(days=1))
    _saw(st, 32, 37, 4000, days=15)
    assert st.trip_looks(*OKA, _at(days=14)) == {}


# ---- 隔多久重查 ----------------------------------------------------------------------

@pytest.mark.parametrize("price, want", [
    (4600, sp.WAIT_NEAR), (5500, sp.WAIT_NEAR),            # 門檻 5,000 的 1.10 倍以內
    (5501, sp.WAIT), (6250, sp.WAIT),                      # 1.10–1.25 倍
    (6251, sp.WAIT_FAR), (15000, sp.WAIT_FAR)])
def test_the_closer_to_the_alert_price_the_sooner_it_is_checked_again(st, price, want):
    _saw(st, 40, 45, 3000)                                 # 別的行程當這個月最低，不套用看板的規則
    _saw(st, 41, 46, price)
    plan = _plan(st)
    assert plan.wait_days(*OKA, _d(41), _d(46), plan.looks(*OKA)[(_d(41), _d(46))]) == want


def test_no_direct_flight_waits_a_week_and_no_threshold_uses_the_middle(st):
    st.record_api_check("brightdata", *OKA, _d(41), _d(46), _at(days=1))
    plan = _plan(st)
    assert plan.wait_days(*OKA, _d(41), _d(46), plan.looks(*OKA)[(_d(41), _d(46))]) == sp.WAIT_FAR
    _saw(st, 40, 45, 3000)
    _saw(st, 42, 47, 99000)
    for plan in (_plan(st, route=None), _plan(st, route={**ROUTE, "destination": "NGO"})):
        assert plan.wait_days(*OKA, _d(42), _d(47), plan.looks(*OKA)[(_d(42), _d(47))]) == sp.WAIT


def test_an_official_price_drop_means_now(st):
    """官網去回加總比上次查的時候便宜 3% 以上 → 馬上，不管離門檻多遠；沒降就照等。"""
    _saw(st, 41, 46, 9000, official=8000)
    for total, due in ((7760, True), (7800, False), (8400, False)):
        plan = _plan(st, legs=_legs((41, 46, total)))
        assert plan.due(*OKA, _d(41), _d(46)) is due, total
    st.record_api_check("brightdata", *OKA, _d(43), _d(48), _at(hours=1), official=8000)      # 上次沒有直飛，也一樣
    assert _plan(st, legs=_legs((43, 48, 7000))).due(*OKA, _d(43), _d(48))


def test_a_near_trip_the_airline_site_covers_can_wait_longer(st):
    """官網看得到這趟、而且沒降：降了會知道，不用常查。看不到的才隔 1.5 天就查。"""
    _saw(st, 40, 45, 3000)
    _saw(st, 41, 46, 5200, official=5100)
    look = _plan(st).looks(*OKA)[(_d(41), _d(46))]
    assert _plan(st, legs=_legs((41, 46, 5100))).wait_days(*OKA, _d(41), _d(46), look) == sp.WAIT
    assert _plan(st).wait_days(*OKA, _d(41), _d(46), look) == sp.WAIT_NEAR                  # 這輪官網沒有票價
    assert _plan(st, legs=_legs((41, 46, 5100))).wait_days(
        *OKA, _d(41), _d(46), (*look[:2], None)) == sp.WAIT_NEAR                            # 上次沒記到官網價


def test_an_official_fare_far_above_the_price_is_some_other_airline(st):
    """最便宜的是樂桃、酷航之類：虎航和捷星的官網看不出它們降價，照樣要常查。"""
    _saw(st, 40, 45, 3000)
    _saw(st, 41, 46, 5200, official=6500, carriers="MM")
    look = _plan(st).looks(*OKA)[(_d(41), _d(46))]
    assert _plan(st, legs=_legs((41, 46, 6500))).wait_days(*OKA, _d(41), _d(46), look) == sp.WAIT_NEAR
    assert _plan(st, legs=_legs((41, 46, 5900))).wait_days(
        *OKA, _d(41), _d(46), (*look[:2], 5900)) == sp.WAIT                                  # 估價本來就有誤差


def test_failed_pages_rest_longer_each_time_and_only_for_that_provider(st):
    trip = (*OKA, _d(41), _d(46))
    plan, other = _plan(st), _plan(st, now=NOW + timedelta(hours=11))
    assert not plan.resting("brightdata", *trip, 3)
    st.record_api_check("brightdata", *trip, _at(hours=2), parsed=False)
    assert plan.resting("brightdata", *trip, 3) and not plan.resting("zenrows", *trip, 3)
    assert not other.resting("brightdata", *trip, 3)                      # 第一次：3 小時
    st.record_api_check("brightdata", *trip, _at(hours=0.5), parsed=False)
    assert other.resting("brightdata", *trip, 3)                          # 第二次：12 小時
    assert not _plan(st, now=NOW + timedelta(hours=12)).resting("brightdata", *trip, 3)
    for h in (0.4, 0.3, 0.2, 0.1):
        st.record_api_check("brightdata", *trip, _at(hours=h), parsed=False)
    assert _plan(st, now=NOW + timedelta(days=6.9)).resting("brightdata", *trip, 3)
    assert not _plan(st, now=NOW + timedelta(days=7)).resting("brightdata", *trip, 3)       # 最多 7 天
    st.record_api_check("brightdata", *trip, AT)                                            # 查成了：重新算
    assert not plan.resting("brightdata", *trip, 3)


def test_a_cheaper_cache_estimate_brings_a_trip_closer(st):
    _saw(st, 40, 45, 3000)
    _saw(st, 41, 46, 9000)
    look = _plan(st).looks(*OKA)[(_d(41), _d(46))]
    waits = [_plan(st).wait_days(*OKA, _d(41), _d(46), look, cached) for cached in (None, 9500, 6000, 5100)]
    assert waits == [sp.WAIT_FAR, sp.WAIT_FAR, sp.WAIT, sp.WAIT_NEAR]


def test_the_cheapest_trip_of_each_month_is_never_left_more_than_three_days(st):
    """看板「每月最低」顯示的就是這些：再貴也要保持新鮮。"""
    _saw(st, 10, 15, 20000, days=2)                        # 1 月
    _saw(st, 11, 16, 20500, days=2)
    _saw(st, 40, 45, 18000, days=4)                        # 2 月
    plan = _plan(st)
    assert plan.board_lows(*OKA) == [(_d(10), _d(15)), (_d(40), _d(45))]
    looks = plan.looks(*OKA)
    assert [plan.wait_days(*OKA, a, b, looks[(a, b)]) for a, b in ((_d(10), _d(15)), (_d(11), _d(16)))] == [
        sp.WAIT, sp.WAIT_FAR]
    assert plan.due(*OKA, _d(40), _d(45)) and not plan.due(*OKA, _d(10), _d(15))


def test_due_counts_from_the_last_look_and_unseen_trips_are_always_due(st):
    _saw(st, 40, 45, 3000)
    _saw(st, 41, 46, 5200, hours=35)
    assert not _plan(st).due(*OKA, _d(41), _d(46)) and _plan(st).due(*OKA, _d(42), _d(47))
    later = NOW + timedelta(hours=2)
    assert _plan(st, now=later).due(*OKA, _d(41), _d(46))


# ---- 通知門檻：跟真的發通知時算的一樣 ------------------------------------------------------

def test_limits_agree_with_the_rule_that_sends_alerts(st):
    rnd = random.Random(3)
    for _ in range(320):
        dep = rnd.randint(5, 90)
        _saw(st, dep, dep + rnd.randint(2, 10), rnd.randint(4800, 9000), days=rnd.uniform(0.1, 16))
    limits, rule, varied = sp.Limits(st, NOW, [ROUTE]), seasonal.rule_from(ROUTE), set()
    for n in range(5, 91):
        want = max([5000] + [t.limit for t in seasonal.levels(st, ROUTE, _d(n), NOW, rule)])
        varied.add(want)
        assert limits.ratio(*OKA, _d(n), 7000) == pytest.approx(7000 / want), n
    assert len(varied) > 5                                 # 真的有跟著季節變，不是都用固定門檻
    assert limits.ratio(*OKA, _d(20), 5400) == pytest.approx(1.08)
    assert limits.ratio("KHH", "NGO", _d(20), 5400) is None


def test_limits_agree_with_the_alerts_where_official_fares_count(st):
    """Google 和官網兩邊都看，「接近門檻」也要照兩邊比較高的那條線算，才會常查那幾趟。"""
    for n in range(5, 16):
        _saw(st, n, n + 5, 5600 + 40 * n, days=2)              # 前段 Google 查過 11 趟，後段沒有
    legs = {(*OKA, _d(n)): 3500.0 + 20 * n for n in range(3, 90)}
    legs.update({("OKA", "KHH", _d(n)): 4000.0 for n in range(3, 100)})
    limits, rule, seen = sp.Limits(st, NOW, [ROUTE], legs), seasonal.rule_from(ROUTE), set()
    for n in range(5, 80):
        found = seasonal.levels(st, ROUTE, _d(n), NOW, rule, legs)
        best = max(found, key=lambda t: t.limit, default=None)
        seen.add((len(found), best and best.official))
        assert limits.ratio(*OKA, _d(n), 7000) == pytest.approx(7000 / max([5000] + [t.limit for t in found])), n
    assert {(2, True), (1, True)} <= seen                  # 兩邊都有時官網比較高的、只有官網的，都測到了


# ---- 先查哪些 ----------------------------------------------------------------------

def test_the_queue_goes_from_most_to_least_promising(st):
    _saw(st, 60, 65, 5100, days=2)                         # 接近門檻、該重查
    _saw(st, 61, 66, 4900, days=2)                         # 更接近
    _saw(st, 62, 67, 5200, hours=5)                        # 接近，但剛查過
    _saw(st, 10, 15, 14000, days=4)                        # 1 月最低，超過 3 天
    _saw(st, 63, 68, 9000, days=5)                         # 太貴：7 天才查
    _saw(st, 1, 6, 4000, days=5)                           # 明天就出發：來不及了，不查
    cached = [(_d(70), _d(75), "GK", 6000.0), (_d(61), _d(66), "GK", 6100.0), (_d(71), _d(76), "MM", 6250.0),
              (_d(72), _d(77), "MM", 6300.0),              # 超過門檻 1.25 倍，不查
              (_d(12), _d(17), "TR", 15000.0)]             # 太貴，也沒比 1 月查過的最低價便宜，不查
    plan = _plan(st)
    got = plan.queue(*OKA, cached, official=[(_d(80), _d(85)), (_d(62), _d(67))], picker=[(_d(90), _d(95))])
    # 60～63 天後在 2 月、70 天後起在 3 月：3 月還沒查過，快取裡最便宜的那趟就是看板會顯示的，先查
    assert [(dep, plan.why[(*OKA, dep, ret)]) for dep, ret, _ in got] == [
        (_d(80), "官網"), (_d(61), "接近門檻"), (_d(60), "接近門檻"), (_d(90), "Picker"),
        (_d(10), "看板最低"), (_d(70), "看板最低"), (_d(71), "快取")]
    assert dict((dep, c) for dep, _, c in got)[_d(61)] == "GK"          # 快取知道的航空公司留著，查的時候才比得到


def test_without_thresholds_every_cache_trip_counts(st):
    plan = _plan(st, route=None)
    got = plan.queue(*OKA, [(_d(30), _d(35), "GK", 50000.0), (_d(31), _d(36), "GK", 60000.0)])
    assert [dep for dep, _, _ in got] == [_d(30), _d(31)]


def test_a_quiet_route_gets_one_trip_even_if_nothing_is_due(st):
    """健康檢查規定每條線 36 小時內要有新的實價：太久沒查到東西就排一趟最久沒查的。"""
    _saw(st, 10, 15, 14000, days=2)                        # 1 月最低
    _saw(st, 40, 45, 15000, days=1)                        # 2 月最低
    assert [t[0] for t in _plan(st).queue(*OKA, [])] == [_d(10)]
    plan = _plan(st)
    plan.queue(*OKA, [])
    assert plan.why[(*OKA, _d(10), _d(15))] == "保底"
    _saw(st, 41, 46, 16000, hours=5)
    assert _plan(st).queue(*OKA, []) == []


# ---- 預估會通知的先查 -----------------------------------------------------------------

TW = timezone(timedelta(hours=8))
SEASON = (_d(30), _d(35))                                  # 官網估 5,800：高於固定門檻 5,000，但比同期便宜三成


def _season(st, now, *, hint=5800, told=None, reason="seasonal"):
    """同期 12 趟 8,000（半天前查的）、官網一趟 hint；told：兩小時前通知過的 (第幾天出發, 價格)。回傳 (plan, 排隊的行程)。"""
    for i in range(12):
        at = (now - timedelta(hours=12)).isoformat(timespec="seconds")
        st.record_api_check("brightdata", *OKA, _d(22 + i), _d(28 + i), at)
        st.record(Offer(*OKA, _d(22 + i), _d(28 + i), 8000.0, "TWD", "IT", 0, "", source="google", provider="brightdata"),
                  observed_at=at)
    if told:
        _told(st, told[0], told[0] + 5, told[1], reason=reason)
    plan = sp.SweepPlan(st, now, legs=_legs((30, 35, hint)), limits=sp.Limits(st, now, [ROUTE]))
    return plan, [t[:2] for t in plan.queue(*OKA, [], official=[SEASON])]


def _told(st, dep, ret, price, *, reason="absolute", days=0):
    """days 天前發過一則通知。"""
    st.record_alert(*OKA, _d(dep), price, reason, return_date=_d(ret), carrier_signature="IT", price_status="verified")
    st.conn.execute("UPDATE alerts SET sent_at = datetime('now', ?) WHERE rowid = last_insert_rowid()", (f"-{days} days",))


@pytest.mark.parametrize("hour, ok", [(7, True), (14, True), (22, True), (23, False), (0, False), (6, False)])
def test_seasonal_deals_are_not_chased_at_night(st, hour, ok):
    """半夜發的早上才看到，票有兩成已經沒了，那一波卻一週內不會再說：7 點後才查。"""
    plan, q = _season(st, datetime(2026, 12, 25, hour, 17, tzinfo=TW))
    assert (SEASON in q, (*OKA, *SEASON) in plan.first) == (ok, ok)


@pytest.mark.parametrize("told, reason, first", [
    (None, None, True),
    ((44, 5800), "absolute", False), ((44, 5800), "seasonal", False),      # 出發日差 14 天：同一波，說過了
    ((16, 5814), "seasonal", False), ((16, 5815), "seasonal", True),       # 預估比說過的低一點就值得查（估價有誤差）
    ((45, 5800), "seasonal", True), ((15, 5800), "seasonal", True),        # 差 15 天：另一波，今天才發過也照查
    ((44, 5800), "full_drop", True),                                        # 傳統航空特價各算各的
])
def test_a_wave_we_already_told_does_not_jump_the_queue(st, told, reason, first):
    """同一波便宜一週內只說一次，查到了也發不出來：不插隊，但還是照一般順序查。"""
    plan, q = _season(st, datetime(2026, 12, 25, 14, 17, tzinfo=TW), told=told, reason=reason)
    assert SEASON in q and ((*OKA, *SEASON) in plan.first) is first


@pytest.mark.parametrize("hour, want", [(14, ["接近門檻"]), (2, [])])
def test_known_seasonal_deals_wait_too(st, hour, want):
    """不只線索：上次 Google 就查到同期低價價位、該重查的，半夜也等早上（看板最低、官網也不會把它排回去）。"""
    now = datetime(2026, 12, 25, hour, 17, tzinfo=TW)
    _season(st, now, hint=9000)
    _saw(st, 36, 41, 5900, days=2.5)
    plan = _plan(st, now=now)
    plan.queue(*OKA, [], official=[(_d(36), _d(41))] if hour == 2 else [])
    assert [plan.why[k] for k in plan.why if k[2] == _d(36)] == want


def test_a_cheaper_hint_beats_an_old_price_that_would_have_to_wait(st):
    """上次查到 5,900（要等明天），現在官網降到固定門檻附近：馬上查。"""
    now = datetime(2026, 12, 25, 2, 17, tzinfo=TW)
    _season(st, now, hint=9000)
    _saw(st, *(30, 35), 5900, days=2.5)
    plan = sp.SweepPlan(st, now, legs=_legs((30, 35, 5100)), limits=sp.Limits(st, now, [ROUTE]))
    assert plan.queue(*OKA, [], official=[SEASON])[0][:2] == SEASON and (*OKA, *SEASON) in plan.first


def test_deals_near_the_fixed_threshold_are_checked_any_time(st):
    """固定門檻附近的，半夜也照查。"""
    plan, q = _season(st, datetime(2026, 12, 25, 2, 17, tzinfo=TW), hint=5200)
    assert q[0] == SEASON and (*OKA, *SEASON) in plan.first


def test_the_limit_just_above_the_fixed_threshold_is_the_seasonal_one(st):
    """門檻 5,000、同期門檻 6,250：5,400 是 0.86 倍，不是 1.08 倍（原本差一成以內就不看同期，漏掉六分之一的線索）。"""
    plan, _ = _season(st, NOW)
    assert plan.limits.ratio(*OKA, _d(30), 5400) == pytest.approx(5400 / 6250)
    assert plan.limits.ratio(*OKA, _d(200), 5400) == pytest.approx(1.08)


def test_days_we_already_told_do_not_jump_the_queue(st):
    """同一天出發 7 天內、同一趟 30 天內發過的，沒有再便宜一成就不會再發：照一般順序重查。"""
    _saw(st, 60, 65, 9000, hours=1)

    def first(price):
        plan = _plan(st, legs=_legs((30, 35, price)))
        assert plan.queue(*OKA, [], official=[SEASON]) == [(*SEASON, None)]            # 不管怎樣都還在排隊
        return (*OKA, *SEASON) in plan.first
    assert first(4900)
    _told(st, 30, 36, 4900)                                 # 同一天出發、晚一天回來
    assert not first(4900) and not first(4500) and first(4400)
    st.conn.execute("UPDATE alerts SET sent_at = datetime('now', '-8 days')")
    assert first(4900)
    _told(st, 30, 35, 4900, days=29)                        # 同一趟
    assert not first(4900)
    st.conn.execute("UPDATE alerts SET sent_at = datetime('now', '-31 days')")
    assert first(4900)
    _told(st, 30, 35, 4000, reason="full_drop")             # 傳統航空特價、史上最低各算各的
    assert first(4900)


# ---- 接到巡檢 ----------------------------------------------------------------------

def _page(price="9,500", airline="Tigerair Taiwan"):
    return (f'<li aria-label="From {price} New Taiwan dollars round trip total. Nonstop flight with {airline}. L"></li>')


class _Filler:
    def __init__(self, *trips):
        self.trips, self.tried = list(trips), []

    def next_trip(self, skip=frozenset()):
        self.tried.append(set(skip))
        return self.trips.pop(0) if self.trips else None


def test_leftover_quota_fills_gaps_and_the_log_says_why_each_was_checked(st):
    asked = []
    v = bd.Verifier(st, NOW, allowance=5, clock=lambda: 0.0, fetcher=lambda *a: asked.append(a) or _page())
    v.plan = _plan(st, legs=_legs((30, 35, 5200)))
    v.official_hints = {OKA: [(_d(30), _d(35))]}
    v.filler = _Filler((*OKA, _d(50), _d(55)), ("KHH", "CTS", _d(51), _d(56)))
    v.sweep([], [OKA])
    assert [a[2] for a in asked] == [_d(30), _d(50), _d(51)]
    assert v.stats["why"] == {"官網": 1, "補缺口": 2} and v.stats["swept"] == 3
    assert v.filler.tried[1] == {(*OKA, _d(50), _d(55))}              # 這輪試過的不再挑
    assert st.trip_looks(*OKA, _at(days=1))[(_d(30), _d(35))][2] == pytest.approx(5200)    # 記下當時的官網估價


CTS = ("KHH", "CTS")
VERIFYING = "<html><head><title>Verifying...</title></head></html>"


def _sweep(st, allowance, pages, *, hints=((30, 35), (31, 36), (32, 37))):
    """高雄飛沖繩有 hints 這幾趟預估會通知的（官網 4,800 起），高雄飛札幌只有快取裡的一趟。回傳 (Verifier, 查了哪幾天)。"""
    asked = []

    def fetch(o, d, dep, ret):
        asked.append((d, (date.fromisoformat(dep) - NOW.date()).days))
        return pages(d, asked)
    v = bd.Verifier(st, NOW, allowance=allowance, clock=lambda: 0.0, fetcher=fetch)
    legs = _legs(*((a, b, 4800 + i) for i, (a, b) in enumerate(hints)))
    v.plan = sp.SweepPlan(st, NOW, legs=legs, limits=sp.Limits(st, NOW, [ROUTE, {**ROUTE, "destination": "CTS"}]))
    v.official_hints, v.filler = {OKA: [(_d(a), _d(b)) for a, b in hints]}, _Filler()
    v.sweep([Offer(*CTS, _d(60), _d(65), 5500.0, "TWD", "IT", 0, "")], [CTS, OKA])
    return v, asked


def test_likely_trips_of_every_route_come_before_anything_else(st):
    """輪流查的話，一半的額度會花在札幌那趟不會通知的。"""
    _saw(st, 80, 85, 20000, route=CTS, hours=2)
    _, asked = _sweep(st, 3, lambda *a: _page())
    assert asked == [("OKA", 30), ("OKA", 31), ("OKA", 32)]
    st.conn.execute("DELETE FROM api_checks WHERE destination = 'OKA'"), st.conn.execute("DELETE FROM observations WHERE destination = 'OKA'")
    assert _sweep(st, 9, lambda *a: _page())[1] == [("OKA", 30), ("OKA", 31), ("OKA", 32), ("CTS", 60)]


def test_a_route_with_nothing_new_for_long_gets_its_turn_first_too(st):
    """線索再多，太久沒查到東西的線也要有一趟（健康檢查規定 36 小時內）。"""
    _saw(st, 80, 85, 20000, route=CTS, hours=19)
    _, asked = _sweep(st, 3, lambda *a: _page())
    assert ("CTS", 60) in asked[:2] and len(asked) == 3


def test_a_likely_trip_is_checked_again_at_once_after_a_failed_page(st):
    """驗證頁是隨機的：預估會通知的馬上再查一次（最多一次），其他的不重查。"""
    _saw(st, 80, 85, 20000, route=CTS, hours=2)
    v, asked = _sweep(st, 9, lambda d, asked: _page() if d == "OKA" and len(asked) == 2 else VERIFYING, hints=((30, 35), (31, 36)))
    assert asked == [("OKA", 30), ("OKA", 30), ("OKA", 31), ("OKA", 31), ("CTS", 60)]
    assert v.stats["sweep_retries"] == 2 and v.stats["swept"] == 3 and v.stats["requests"] == 5
    assert st.failed_pages("brightdata", *OKA, _d(31), _d(36))[0] == 1      # 同一輪連兩次只算一次：三小時後就能再試
    st.record_api_check("brightdata", *OKA, _d(31), _d(36), _at(hours=-3), parsed=False)
    assert st.failed_pages("brightdata", *OKA, _d(31), _d(36))[0] == 2


def test_sweepers_in_the_same_run_see_what_the_last_one_checked(st):
    plan = _plan(st)
    v = bd.Verifier(st, NOW, allowance=1, clock=lambda: 0.0, fetcher=lambda *a: _page())
    v.plan, v.official_hints, v.filler = plan, {("KHH", "CTS"): [(_d(30), _d(35))]}, _Filler()
    v.sweep([], [("KHH", "CTS")])
    sw = cd.ColdSweeper(st, NOW, left=1, fetcher=lambda *a: _page())
    sw.plan, sw.official_hints = plan, {("KHH", "CTS"): [(_d(30), _d(35)), (_d(31), _d(36))]}
    assert sw.queues([])[("KHH", "CTS")][0][:2] == (_d(31), _d(36))


def test_a_check_without_official_fares_keeps_the_last_known_one(st):
    """警報驗證在抓官網之前，那次沒有官網價可記：留著上次的，之後才比得出有沒有降。"""
    st.record_api_check("brightdata", *OKA, _d(30), _d(35), _at(days=1), official=5200)
    st.record_api_check("brightdata", *OKA, _d(30), _d(35), _at(hours=1))
    assert st.trip_looks(*OKA, _at(days=14))[(_d(30), _d(35))][2] == 5200


def test_an_old_checks_table_gets_the_new_columns(tmp_path):
    """正式 prices.db 的 api_checks 沒有 official、fails：開檔時補上，舊的失敗頁當成失敗過一次。"""
    db = tmp_path / "prices.db"
    Store(str(db)).close()
    con = sqlite3.connect(db)
    for col in ("official", "fails"):
        con.execute(f"ALTER TABLE api_checks DROP COLUMN {col}")
    con.execute("INSERT INTO api_checks VALUES ('brightdata','KHH','OKA',?,?,?,1)", (_d(30), _d(35), _at(days=1)))
    con.execute("INSERT INTO api_checks VALUES ('brightdata','KHH','OKA',?,?,?,0)", (_d(31), _d(36), _at(days=1)))
    con.commit()
    con.close()
    st = Store(str(db))
    assert st.trip_looks(*OKA, _at(days=14)) == {(_d(30), _d(35)): (pytest.approx(sp._julian(NOW) - 1), None, None)}
    assert st.failed_pages("brightdata", *OKA, _d(31), _d(36)) == (1, pytest.approx(sp._julian(NOW) - 1))
    st.record_api_check("brightdata", *OKA, _d(31), _d(36), AT, parsed=False)
    assert st.failed_pages("brightdata", *OKA, _d(31), _d(36))[0] == 2
    st.close()


def test_the_runner_gives_every_sweeper_the_same_plan(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n  seasonal: {min_samples: 3}\n"
                   "routes:\n  - origin: KHH\n    destination: CTS\n    absolute_threshold: 12000\n", encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers",
                        lambda *a, **k: [Offer("KHH", "CTS", _d(50), _d(55), 19999.0, "TWD", "IT", 0, "100")])
    monkeypatch.setattr(runner_mod, "notify", lambda *a, **k: ["line"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.setattr(runner_mod.tigerair_calendar, "collect",
                        lambda *a: ({("KHH", "CTS", _d(30)): 4000.0, ("CTS", "KHH", _d(35)): 4000.0}, {}))
    seen, ratios = {}, set()

    def sweep(s, name):
        seen[name] = s
        ratios.add(round(s.plan.limits.ratio("KHH", "CTS", _d(30), 13200), 6))
    for name, mod, cls in (("bd", runner_mod.brightdata, "Verifier"), ("cd", runner_mod.chocodata, "ColdSweeper"),
                           ("sa", runner_mod.scrapingant, "Sweeper"), ("zr", runner_mod.zenrows, "GapSweeper")):
        monkeypatch.setattr(mod, "configured", lambda: True)
        monkeypatch.setattr(getattr(mod, cls), "_allowance", lambda s: 0)
        monkeypatch.setattr(getattr(mod, cls), "sweep", lambda s, *a, name=name: sweep(s, name))
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW)
    plan = seen["bd"].plan
    assert set(seen) == {"bd", "cd", "sa", "zr"} and all(s.plan is plan for s in seen.values())
    assert plan.official("KHH", "CTS", _d(30), _d(35)) == 10500                    # 虎航 4,000＋1,250，去回各一
    assert ratios == {1.1}
    assert seen["bd"].filler.legs is plan.legs and seen["bd"].filler.rule.min_samples == 3
