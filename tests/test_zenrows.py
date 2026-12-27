"""ZenRows 補同期資料（ADR 0005、0006）的測試。零真實 API：一律注入假的 session／usage／fetch。"""
from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import chocodata_flights as cd                      # noqa: E402
from farehunter import gap_fill                                     # noqa: E402
from farehunter import official_fares                               # noqa: E402
from farehunter import seasonal                                     # noqa: E402
from farehunter import zenrows_flights as zr                        # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS, Offer   # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 12, 25, 6, 17, tzinfo=timezone.utc)
AT = NOW.isoformat(timespec="seconds")
KEY = "zr-live-ab+c/d=1"
OKA, NGO = ("KHH", "OKA"), ("KHH", "NGO")


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _at(**ago):
    return (NOW - timedelta(**ago)).isoformat(timespec="seconds")


def _page(price="9,500", airline="Tigerair Taiwan", nonstop=True):
    stop = "Nonstop flight" if nonstop else "1 stop flight"
    return (f'<html><li aria-label="From {price} New Taiwan dollars round trip total. {stop} '
            f'with {airline}. Leaves Kaohsiung at 6:50 AM."></li></html>')


@pytest.fixture
def st(tmp_path):
    s = Store(str(tmp_path / "p.db"))
    yield s
    s.close()


def _seen(st, route, dep, ret, *, at=None, price=9500.0, **kw):
    st.record(Offer(*route, _d(dep), _d(ret), price, "TWD", "IT", kw.get("stops", 0), "",
                    fare_class=kw.get("fare_class", "any"), source=kw.get("source", "google"),
                    provider=kw.get("provider", "brightdata")), observed_at=at or _at(days=1))


class _Resp:
    def __init__(self, status=200, text="", body=None):
        self.status_code, self.text, self._body = status, text, body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class _Session:
    """依序回 out 裡的東西；是例外就丟出去。"""
    def __init__(self, *out):
        self.out, self.calls = list(out), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        x = self.out.pop(0)
        if isinstance(x, Exception):
            raise x
        return x


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    waits = []
    monkeypatch.setattr(zr.time, "sleep", waits.append)
    return waits


# ---- 抓取：住宅 IP、金鑰遮罩、斷線重試 ----------------------------------------------

def test_fetch_uses_residential_us_exit_and_returns_the_page(monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", KEY)
    s = _Session(_Resp(200, _page()))
    assert zr.fetch(*OKA, _d(30), _d(35), session=s) == _page()
    (url, kw), = s.calls
    assert url == zr.API_URL and kw["params"] == {
        "apikey": KEY, "url": bd.search_url(*OKA, _d(30), _d(35)),
        "premium_proxy": "true", "proxy_country": "us"}      # google.com 不開住宅 IP 會回 400 REQS002


def test_errors_never_contain_the_key(monkeypatch, _no_waiting):
    monkeypatch.setenv("ZENROWS_API_KEY", KEY)
    with pytest.raises(zr.ZenRowsError) as e:
        zr.fetch(*OKA, _d(30), _d(35), session=_Session(
            _Resp(400, "", {"code": "REQS002", "title": f"bad {KEY} {quote_plus(KEY)}"})))
    assert "HTTP 400 REQS002" in str(e.value) and KEY not in str(e.value) and quote_plus(KEY) not in str(e.value)
    boom = requests.ConnectionError(f"failed https://api.zenrows.com/v1/?apikey={quote_plus(KEY)}")
    with pytest.raises(zr.ZenRowsError) as e:
        zr.fetch(*OKA, _d(30), _d(35), session=_Session(boom, boom))
    assert str(e.value) == "transport: ConnectionError" and e.value.__cause__ is None
    assert _no_waiting == [zr.RETRY_WAIT_S]


def test_a_dropped_connection_is_retried_once_but_a_timeout_is_not(monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", KEY)
    s = _Session(requests.ConnectionError("x"), _Resp(200, _page()))
    assert zr.fetch(*OKA, _d(30), _d(35), session=s) == _page() and len(s.calls) == 2
    s = _Session(requests.ReadTimeout("x"), _Resp(200, _page()))
    with pytest.raises(zr.ZenRowsError):
        zr.fetch(*OKA, _d(30), _d(35), session=s)
    assert len(s.calls) == 1


@pytest.mark.parametrize("resp", [_Resp(402, "", {"code": "X"}), _Resp(403, "", {"code": "AUTH004"})])
def test_out_of_credits_is_its_own_error(monkeypatch, resp):
    monkeypatch.setenv("ZENROWS_API_KEY", KEY)
    with pytest.raises(cd.ChocoDataExhausted):                       # 巡檢會把它當成「本輪停」
        zr.fetch(*OKA, _d(30), _d(35), session=_Session(resp))


# ---- 額度 ------------------------------------------------------------------------

def test_remaining_reads_the_plan_with_the_key_in_a_header(monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", KEY)
    s = _Session(_Resp(200, "", {"usage_credits": 145, "credit_limit": 5000, "period_ends_at": "2027-01-24T15:14:03Z"}))
    assert zr.remaining(s) == (4855, datetime(2027, 1, 24, 15, 14, 3, tzinfo=timezone.utc))
    (url, kw), = s.calls
    assert url == zr.DETAILS_URL and kw["headers"] == {"X-API-Key": KEY} and KEY not in url
    assert zr.remaining(_Session(_Resp(500))) is None
    assert zr.remaining(_Session(_Resp(200, "", {"usage_credits": 1}))) is None
    assert zr.remaining(_Session(requests.ConnectionError(KEY))) is None


def test_allowance_spreads_the_pages_until_the_reset(st):
    end = NOW + timedelta(days=31)
    assert zr.allowance(st, NOW, (4855, end)) == 1                   # (4855-500)/10 ＝ 435 頁 ÷ 31 天 ＝ 14
    for _ in range(14):
        st.record_api_usage(zr.PROVIDER, NOW.date().isoformat(), ok=True)
    assert zr.allowance(st, NOW, (4715, end)) == 0                   # 今天的份用完
    assert zr.allowance(st, NOW, (zr.RESERVE_CREDITS + 9, end)) == 0      # 只剩緩衝
    st2_day = (NOW + timedelta(days=1)).date().isoformat()
    assert st.api_usage_since(zr.PROVIDER, st2_day) == 0
    assert zr.allowance(st, NOW + timedelta(days=1), (4715, end)) == 1


def test_allowance_without_usage_falls_back_to_fixed_caps(st):
    assert zr.allowance(st, NOW, None) == 1
    for _ in range(zr.FALLBACK_DAILY_MAX):
        st.record_api_usage(zr.PROVIDER, NOW.date().isoformat(), ok=True)
    assert zr.allowance(st, NOW, None) == 0


# ---- 選哪一天 --------------------------------------------------------------------

def _gaps(st, *routes, legs=None, left=1, fetch=None, rule=None):
    return zr.GapSweeper(st, NOW, routes or (OKA,), left=left, legs=legs, rule=rule,
                         fetcher=fetch or (lambda *a: _page()))


def _picker(st, *routes, legs=None):
    return gap_fill.GapPicker(st, NOW, routes or (OKA,), legs=legs)


def test_the_gap_count_is_what_the_seasonal_rule_sees(st):
    """缺口算的趟數要跟同期低價拿來比的趟數完全一樣，否則會補錯地方。"""
    rnd = random.Random(7)
    for _ in range(300):
        dep = rnd.randint(-3, 130)
        _seen(st, OKA, dep, dep + rnd.randint(1, 12), at=_at(days=rnd.uniform(0, 16)),
              stops=rnd.choice([0, 0, 0, 1]), fare_class=rnd.choice(["any", "any", "full"]),
              source=rnd.choice(["google", "google", "aviasales"]), provider=rnd.choice(["brightdata", "serpapi"]))
    _seen(st, OKA, 1, 6, at=_at(hours=2))                          # 查的時候明天就出發：兩邊都不算
    _seen(st, OKA, 5, 10, at=_at(hours=12))
    g = _picker(st)
    days = g._days()
    counts = gap_fill._counts([date.fromisoformat(a) for a, _ in g._seen_trips(*OKA)], days, 14)
    just_after = (NOW + timedelta(seconds=1)).isoformat(timespec="seconds")
    for i, day in enumerate(days):
        want = st.recent_trip_prices(*OKA, (day - timedelta(days=14)).isoformat(), (day + timedelta(days=14)).isoformat(),
                                     _at(days=14), just_after, MIN_STAY_NIGHTS, MAX_STAY_NIGHTS)
        assert counts[i] == len(want), day


def test_a_stretch_that_is_almost_complete_comes_first(st):
    """名古屋 30～38 天後那段已有 9 趟、差 1 趟就能判斷；沖繩整條都沒查過。先補名古屋。"""
    for i in range(9):
        _seen(st, NGO, 30 + i, 35 + i)
    g = _picker(st, OKA, NGO)
    o, d, dep, _ = g.next_trip()
    assert (o, d) == NGO and 16 <= (date.fromisoformat(dep) - NOW.date()).days <= 52
    assert dep not in {_d(30 + i) for i in range(9)}                 # 換一個還沒查過的出發日
    assert g.gap_days == 2 * len(g._days())                          # 兩條線每一天都還不到 10 趟


def test_each_pick_sees_what_the_last_one_found_and_skips_what_was_just_tried(st):
    """Bright Data 一輪會連續挑好幾趟：查到的馬上算進同期，沒查成的（斷線）這輪不再挑。"""
    g, picked = _picker(st, OKA, NGO), []
    for _ in range(4):
        trip = g.next_trip(set(picked))
        picked.append(trip)
        if len(picked) != 2:                                         # 第 2 趟沒查成
            _seen(st, trip[:2], *((date.fromisoformat(x) - NOW.date()).days for x in trip[2:]), at=AT)
    assert len(set(picked)) == 4
    seen = {(*r, a, b) for r in (OKA, NGO) for a, b in g._seen_trips(*r)}
    assert seen == set(picked) - {picked[1]}
    g.next_trip()
    assert {(*r, a, b) for r in (OKA, NGO) for a, b in g._seen[r]} == seen


def _legs(route, cheap_dep, cheap_stay=3):
    """虎航官網：每天都有飛、單程 3,000，只有這一組特別便宜。"""
    o, d = route
    legs = {(o, d, _d(n)): 3000.0 for n in range(2, 121)} | {(d, o, _d(n)): 3000.0 for n in range(2, 131)}
    legs[(o, d, _d(cheap_dep))] = legs[(d, o, _d(cheap_dep + cheap_stay))] = 1000.0
    return legs


def test_among_equally_good_days_tigerairs_cheapest_is_checked_first(st):
    legs = _legs(OKA, 60)
    assert _picker(st, legs=legs).next_trip() == (*OKA, _d(60), _d(63))
    _seen(st, OKA, 60, 66)                                          # 那天已經查過一趟：換別的出發日
    dep = _picker(st, legs=legs).next_trip()[2]
    assert dep != _d(60)


def _wd(n):
    return date.fromisoformat(_d(n)).weekday()


def test_a_weekday_that_may_not_fly_is_skipped_after_one_miss(st):
    """看不出那天有沒有飛（沒查到過直飛、虎航官網也沒班次）：落空一次就整天跳過，不把每種回程都試一遍。"""
    g = _picker(st)
    st.record_api_check("brightdata", *OKA, _d(60), _d(65), _at(days=2), parsed=True)          # 查過、沒有直飛
    misses = g._misses(*OKA)
    assert misses == [(_d(60), _d(65))]
    assert g._trip_on(*OKA, date.fromisoformat(_d(67)), set(), {}, misses) is None              # 同一個星期幾
    assert g._trip_on(*OKA, date.fromisoformat(_d(61)), set(), {}, misses) == (_d(61), _d(66))
    assert g._trip_on(*OKA, date.fromisoformat(_d(81)), set(), {}, misses) == (_d(81), _d(86))  # 隔超過兩週


def test_a_day_that_flies_only_skips_the_returns_that_failed(st):
    """那天確定有飛（虎航官網有班次，或附近查到過直飛）：只跳過落空的那個回程星期幾。"""
    legs = _legs(OKA, 60, cheap_stay=5)
    assert _picker(st, legs=legs).next_trip() == (*OKA, _d(60), _d(65))
    st.record_api_check("brightdata", *OKA, _d(67), _d(72), _at(days=2), parsed=True)          # 差 7 天，去回星期幾都相同
    dep, ret = _picker(st, legs=legs).next_trip()[2:]
    assert dep == _d(60) and date.fromisoformat(ret).weekday() != _wd(65)
    # 虎航官網沒班次、但附近同一個星期幾出發查到過直飛：一樣只跳過那個回程
    g, day = _picker(st), date.fromisoformat(_d(60))
    assert g._no_return_on(day, {(_d(53), _d(57))}, [(_d(67), _d(72))], False) == {_wd(72)}
    # 同樣去回星期幾的查到過了（班表換季、當時賣完）：不跳
    assert g._no_return_on(day, {(_d(53), _d(58))}, [(_d(67), _d(72))], False) == set()


def test_trips_anyone_checked_recently_are_not_repeated(st):
    legs = _legs(OKA, 60)
    st.record_api_check("scrapingant", *OKA, _d(60), _d(63), _at(days=2), parsed=False)       # 解析不到
    o, d, dep, ret = _picker(st, legs=legs).next_trip()
    assert (dep, ret) != (_d(60), _d(63))


def test_nothing_is_spent_when_every_stretch_has_plenty(st):
    for dep in range(2, 121):
        for stay in (4, 5, 6):
            _seen(st, OKA, dep, dep + stay)
    asked = []
    g = _gaps(st, left=5, fetch=lambda *a: asked.append(a) or _page())
    g.sweep()
    assert asked == [] and g.stats["requests"] == 0 and g.stats["gap_days"] == 0


# ---- 巡檢與主流程 -----------------------------------------------------------------

def test_sweep_records_the_price_under_its_own_provider_and_stops_at_the_allowance(st):
    g = _gaps(st, left=2)
    g.sweep()
    assert (g.stats["requests"], g.stats["ok"], g.stats["recorded"]) == (2, 2, 2)
    assert "hinted" not in g.stats and g.stats["gap_days"] == len(g.gaps._days())
    rows = st.conn.execute("SELECT DISTINCT source, provider FROM observations").fetchall()
    assert [tuple(r) for r in rows] == [("google", "zenrows")]
    assert st.api_usage_since(zr.PROVIDER, NOW.date().isoformat()) == 2


def test_out_of_credits_stops_the_run(st):
    asked = []

    def fetch(*a):
        asked.append(a)
        raise zr.ZenRowsExhausted("HTTP 402")

    g = _gaps(st, left=3, fetch=fetch)
    g.sweep()
    assert len(asked) == 1 and g.stats["exhausted"] and st.exhaustion(zr.PROVIDER)


def _run(tmp_path, monkeypatch, fetch=None, seasonal="true"):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
                   f"  seasonal: {seasonal}\n"
                   "routes:\n  - origin: KHH\n    destination: NGO\n    absolute_threshold: 1000\n"
                   "    sweep_alerts: true\n", encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers",
                        lambda *a, **k: [Offer("KHH", "NGO", _d(30), _d(35), 9000.0, "TWD", "IT", 0, "180")])
    sent = []
    monkeypatch.setattr(runner_mod, "notify", lambda o, v, s=None, **k: sent.append((o.price, v.reason)) or ["line"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.setattr(zr, "fetch", fetch or (lambda *a: (_ for _ in ()).throw(AssertionError("不該抓"))))
    monkeypatch.setattr(zr, "remaining", lambda *a: (4855, NOW + timedelta(days=30)))
    monkeypatch.setattr(zr.GapSweeper, "usage_fetcher", staticmethod(lambda: (4855, NOW + timedelta(days=30))))
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    return runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW), sent


def test_the_runner_fills_gaps_and_a_cheap_price_it_finds_alerts(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", "k")
    summary, sent = _run(tmp_path, monkeypatch, lambda *a: _page("990"))
    assert summary["zenrows"]["requests"] == zr.PER_RUN_MAX and zr.PROVIDER in runner_mod.SWEEP_PROVIDERS
    assert sent == [(990.0, "absolute")] and summary["alerts"] == 1
    con = sqlite3.connect(tmp_path / "prices.db")
    assert con.execute("SELECT google_requests FROM monitor_runs").fetchone()[0] == zr.PER_RUN_MAX
    con.close()


def test_the_runner_passes_the_configured_season_rule_and_official_fares(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", "k")
    legs = {("KHH", "NGO", _d(60)): 1000.0}
    monkeypatch.setattr(runner_mod.tigerair_calendar, "collect", lambda *a: (legs, {}))
    got = {}
    real = zr.GapSweeper

    class Spy(real):
        def __init__(self, store, now, routes, **kw):
            got.update(kw, routes=routes)
            super().__init__(store, now, routes, **kw)

    monkeypatch.setattr(zr, "GapSweeper", Spy)
    _run(tmp_path, monkeypatch, lambda *a: _page(), seasonal="{min_samples: 3}")
    assert got["rule"] == seasonal.Rule(min_samples=3)
    assert got["legs"] == official_fares.estimate(legs, {})          # 換成估計的含稅價
    assert got["routes"] == [("KHH", "NGO")]


def test_without_a_key_it_is_never_called(tmp_path, monkeypatch):
    summary, _ = _run(tmp_path, monkeypatch)
    assert "zenrows" not in summary


def test_a_broken_zenrows_does_not_stop_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENROWS_API_KEY", "k")
    monkeypatch.setattr(zr.GapSweeper, "sweep", lambda s: (_ for _ in ()).throw(RuntimeError("壞了")))
    summary, _ = _run(tmp_path, monkeypatch)
    assert "zenrows" not in summary and summary["recorded"] == 1


def test_usage_panel_shows_the_last_30_days(tmp_path):
    from farehunter.export_web import export
    db = tmp_path / "p.db"
    Store(str(db)).close()
    assert export(str(db), str(tmp_path / "d.json"), now=NOW)["usage"]["zenrows"] is None
    st = Store(str(db))
    st.record_api_usage(zr.PROVIDER, (NOW.date() - timedelta(days=31)).isoformat(), ok=True)   # 滾出視窗
    st.record_api_usage(zr.PROVIDER, (NOW.date() - timedelta(days=2)).isoformat(), ok=False)
    st.record_api_usage(zr.PROVIDER, NOW.date().isoformat(), ok=True)
    st.close()
    z = export(str(db), str(tmp_path / "d.json"), now=NOW)["usage"]["zenrows"]
    assert (z["used"], z["ok"], z["limit"], z["today"]) == (2, 1, zr.WINDOW_MAX, 1)
