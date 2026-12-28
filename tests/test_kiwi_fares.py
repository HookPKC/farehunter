"""Kiwi 公開查詢服務當巡檢線索（kiwi_fares、sweep_plan 的排隊）。零真實 API。"""
from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import farehunter.runner as runner_mod                              # noqa: E402
from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import kiwi_fares as kf                             # noqa: E402
from farehunter import sweep_plan as sp                             # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

REAL_FETCH = kf.fetch                # conftest 會把 kf.fetch 換成一律失敗
NOW = datetime(2026, 12, 28, 6, 17, tzinfo=timezone.utc)
ROUTE = {"origin": "TPE", "destination": "NRT", "absolute_threshold": 8000}
NRT, KIX = ("TPE", "NRT"), ("TPE", "KIX")


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


@pytest.fixture
def st(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    yield store
    store.close()


def _trip(dep, ret, price, *, stops=(0, 0), currency="TWD", airline="MM"):
    """Kiwi 回應裡的一個行程（2026-12-28 實測的形狀，縮小）。"""
    leg = lambda day, n: {"departureTime": f"{day}T06:50:00", "arrivalTime": f"{day}T10:55:00",   # noqa: E731
                          "stops": n, "segments": [{"carrier": airline}]}
    return {"id": "x", "price": price, "priceFormatted": f"{price:.0f} {currency}",
            "outbound": leg(dep, stops[0]), "inbound": leg(ret, stops[1])}


# ---- 問對問題、看懂回答 ---------------------------------------------------------------

class _Session:
    def __init__(self, text="", status=200, error=None):
        self.text, self.status_code, self.error, self.sent = text, status, error, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.sent.append((url, json, headers, timeout))
        if self.error:
            raise self.error
        return self


def _answer(trips, *, sse=False):
    text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"itineraries": trips}}})
    return f"event: message\ndata: {text}\n\n" if sse else text


def test_the_question_asks_for_exactly_what_we_notify_about():
    """直飛、住 3–7 晚、台幣、最便宜的在前。參數名稱是 2026-12-28 實測的；送出去的不含專案名稱。"""
    s = _Session(_answer([]))
    assert REAL_FETCH("TPE", "NRT", date(2027, 1, 5), date(2027, 2, 3), session=s) == []
    (url, body, headers, timeout), = s.sent
    asked = body["params"]["arguments"]
    assert url == "https://mcp.kiwi.com" and body["params"]["name"] == "search-flight" and timeout
    assert asked == {"flyFrom": "TPE", "flyTo": "NRT", "departureDate": "05/01/2027", "departureDateTo": "03/02/2027",
                     "nights_in_dst_from": 3, "nights_in_dst_to": 7, "max_sector_stopovers": 0, "adults": 1,
                     "currency": "TWD", "cabinClass": "M", "sort": "price", "locale": "en"}
    assert "farehunter" not in json.dumps([body, headers]).lower()


def test_no_outside_service_is_told_the_project_name():
    """不用金鑰的來源只靠識別字串辨識我們：寫用途就好，不寫專案或個人名稱。"""
    from farehunter import jetstar_calendar, tigerair_calendar
    for module in (kf, jetstar_calendar, tigerair_calendar):
        agent = module.HEADERS["User-Agent"].lower()
        assert agent.startswith("fare-check") and "farehunter" not in agent and "hook" not in agent, module.__name__


def test_both_response_formats_are_understood():
    trips = [_trip("2027-01-05", "2027-01-10", 8460)]
    for sse in (False, True):
        assert REAL_FETCH("TPE", "NRT", date(2027, 1, 5), date(2027, 2, 3), session=_Session(_answer(trips, sse=sse))) == trips
    as_text = json.dumps({"result": {"content": [{"type": "text", "text": json.dumps({"itineraries": trips})}]}})
    assert REAL_FETCH("TPE", "NRT", date(2027, 1, 5), date(2027, 2, 3), session=_Session(as_text)) == trips


@pytest.mark.parametrize("session", [
    _Session("oops", 500), _Session("<html>"), _Session("{}"), _Session('{"error": {"message": "slow down"}}'),
    _Session('{"result": {"isError": true, "content": []}}'), _Session('{"result": {"structuredContent": {"itineraries": 5}}}'),
    _Session('{"result": {"structuredContent": {"itineraries": [], "error": "busy"}}}'),
    _Session(error=requests.ReadTimeout("x")), _Session(error=requests.ConnectionError("x"))])
def test_anything_unexpected_is_one_kind_of_error(session):
    with pytest.raises(kf.KiwiError):
        REAL_FETCH("TPE", "NRT", date(2027, 1, 5), date(2027, 2, 3), session=session)


def test_every_trip_is_checked_because_unknown_parameters_are_silently_ignored():
    first, last = date(2027, 1, 5), date(2027, 2, 3)
    good = [_trip("2027-01-05", "2027-01-08", 9000), _trip("2027-02-03", "2027-02-10", 9100),
            _trip("2027-01-05", "2027-01-08", 8800, airline="TR")]
    bad = [_trip("2027-01-06", "2027-01-11", 250, currency="EUR"), _trip("2027-01-06", "2027-01-11", 5000, stops=(0, 1)),
           _trip("2027-01-06", "2027-01-11", 5000, stops=(1, 0)), _trip("2027-01-06", "2027-01-08", 5000),
           _trip("2027-01-06", "2027-01-14", 5000), _trip("2027-01-04", "2027-01-09", 5000),
           _trip("2027-02-04", "2027-02-09", 5000), _trip("2027-01-06", "2027-01-11", 0), {"price": 5000}, None]
    assert sorted(kf.parse(good + bad, first, last)) == [("2027-01-05", "2027-01-08", 8800.0),
                                                         ("2027-02-03", "2027-02-10", 9100.0)]
    with pytest.raises(kf.KiwiError):                # 整批都不合：多半是參數又改名、條件被忽略
        kf.parse(bad, first, last)
    assert kf.parse([], first, last) == []           # 沒有班次不算錯


# ---- 輪流問、慢慢問 -----------------------------------------------------------------

def test_two_hours_cover_four_months_without_gaps():
    runs = [kf.windows(NOW + timedelta(hours=h)) for h in range(3)]
    spans = sorted(runs[0] + runs[1])
    assert [len(r) for r in runs] == [2, 2, 2] and set(runs[2]) == set(runs[0])
    assert spans[0][0] == NOW.date() + timedelta(days=3) and len(set(spans)) == 4
    assert all((b[0] - a[1]).days == 1 for a, b in zip(spans, spans[1:]))
    assert (spans[-1][1] - spans[0][0]).days + 1 == 120


def _collect(st, now=NOW, fail=(), routes=(NRT, KIX), price=9000, empty=()):
    """fail／empty：哪些線失敗、回空的；True＝全部。"""
    asked = []

    def fetch(o, d, first, last):
        asked.append((o, d))
        if fail is True or (o, d) in fail:
            raise kf.KiwiError("HTTP 500")
        if empty is True or (o, d) in empty:
            return []
        day = first.isoformat()
        return [_trip(day, (first + timedelta(days=5)).isoformat(), price)]
    return kf.collect(st, now, routes, fetcher=fetch), asked


def test_each_window_is_replaced_as_a_whole_and_the_others_stay(st):
    stats, asked = _collect(st)
    assert stats == {"requests": 4, "ok": 4, "trips": 4, "empty": 0, "errors": 0, "skipped": ""}
    assert asked == [NRT, KIX, NRT, KIX]                                 # 每條線先問完一段，再問第二段
    _collect(st, NOW + timedelta(hours=1), price=9500)
    _collect(st, NOW + timedelta(hours=2), price=8000)
    rows = {r[0]: r[2] for r in st.kiwi_fares(*NRT, _d(2), "2026-01-01")}
    mine, others = kf.windows(NOW), kf.windows(NOW + timedelta(hours=1))
    assert rows == {**{w[0].isoformat(): 8000.0 for w in mine}, **{w[0].isoformat(): 9500.0 for w in others}}
    st.record_kiwi_fares(*KIX, _d(500), _d(530), [], (NOW + timedelta(days=60)).isoformat())
    assert all(r[0] >= _d(60) for r in st.kiwi_fares(*NRT, "2026-01-01", "2026-01-01"))       # 已出發的順手清掉


def test_a_down_service_is_left_alone_for_a_few_hours(st):
    many = [("TPE", x) for x in ("NRT", "KIX", "CTS", "FUK", "OKA")]
    stats, asked = _collect(st, fail=True, routes=many)
    assert len(asked) == kf.GIVE_UP and (stats["ok"], stats["errors"]) == (0, 2)
    again, asked = _collect(st, NOW + timedelta(hours=kf.RETRY_HOURS - 1), routes=many)
    assert asked == [] and again["skipped"] == "failing"
    back, asked = _collect(st, NOW + timedelta(hours=kf.RETRY_HOURS), routes=many)
    assert back["ok"] == 10 and st.exhaustion(kf.NAME) is None
    _, asked = _collect(st, NOW + timedelta(hours=kf.RETRY_HOURS + 1), routes=many)
    assert len(asked) == 10


def test_an_empty_answer_never_wipes_the_hints_we_have(st):
    """問太快時 Kiwi 回的就是空清單，跟沒有班次分不出來：舊線索留著，別條線照問，但不算問到。"""
    _collect(st)
    four = [NRT, KIX, ("TPE", "CTS"), ("TPE", "OKA")]
    stats, asked = _collect(st, NOW + timedelta(hours=2), empty=four[:3], routes=four)
    assert asked == four * 2 and (stats["ok"], stats["empty"], stats["errors"]) == (2, 6, 0)
    assert [r[2] for r in st.kiwi_fares(*NRT, _d(2), "2026-01-01")] == [9000.0] * 2 and st.exhaustion(kf.NAME) is None
    stats, _ = _collect(st, NOW + timedelta(hours=5), empty=True)                    # 整輪都空的：一定有問題，先休息
    assert stats["empty"] == 4 and _collect(st, NOW + timedelta(hours=6))[0]["skipped"] == "failing"


def test_scattered_failures_do_not_stop_the_rest(st):
    cts, oka = ("TPE", "CTS"), ("TPE", "OKA")
    stats, asked = _collect(st, fail=[NRT, cts], routes=[NRT, KIX, cts, oka])        # 錯、對、錯、對：沒有連續兩次
    assert asked == [NRT, KIX, cts, oka] * 2 and (stats["ok"], stats["errors"]) == (4, 4)
    assert st.exhaustion(kf.NAME) is None


# ---- 排隊：預估會通知的先查 -------------------------------------------------------------

def _hint(st, *trips, hours=0.0, route=NRT):
    st.record_kiwi_fares(*route, "2020-01-01", "2020-01-02", [(_d(a), _d(b), p) for a, b, p in trips],
                         (NOW - timedelta(hours=hours)).isoformat(timespec="seconds"))


def _saw(st, dep, ret, price, *, days):
    at = (NOW - timedelta(days=days)).isoformat(timespec="seconds")
    st.record(Offer(*NRT, _d(dep), _d(ret), price, "TWD", "MM", 0, "", source="google", provider="brightdata"), observed_at=at)
    st.record_api_check("brightdata", *NRT, _d(dep), _d(ret), at)


def _plan(st, legs=None, limits=True):
    return sp.SweepPlan(st, NOW, legs=legs, limits=limits and sp.Limits(st, NOW, [ROUTE], legs) or None)


def _queue(st, *, legs=None, official=(), cached=(), limits=True):
    plan = _plan(st, legs, limits)
    q = plan.queue(*NRT, cached, official=[(_d(a), _d(b)) for a, b in official])
    n = lambda day: (date.fromisoformat(day) - NOW.date()).days          # noqa: E731
    return [(plan.why[(*NRT, dep, ret)], n(dep), n(ret)) for dep, ret, _ in q], plan


def test_hints_that_should_trigger_an_alert_go_first_whoever_they_come_from(st):
    """門檻 8,000：Kiwi 8,172 換算 7,600（0.95 倍）、官網 7,840（0.98 倍）、Kiwi 8,860 換算 8,240（1.03 倍）。"""
    _hint(st, (40, 45, 8860), (50, 55, 8172), (60, 65, 9100))            # 9,100 → 8,463 是 1.06 倍：不算
    _saw(st, 70, 75, 8100, days=2)                                       # 接近門檻、該重查
    legs = {(*NRT, _d(30)): 3920.0, ("NRT", "TPE", _d(35)): 3920.0, (*NRT, _d(31)): 6000.0, ("NRT", "TPE", _d(36)): 6000.0}
    got, plan = _queue(st, legs=legs, official=[(31, 36), (30, 35)])
    assert got == [("Kiwi", 50, 55), ("官網", 30, 35), ("Kiwi", 40, 45), ("官網", 31, 36), ("接近門檻", 70, 75)]
    assert plan.guess[(*NRT, _d(50), _d(55))] == pytest.approx(8172 * kf.GOOGLE_RATIO) and len(plan.guess) == 3


def test_one_return_per_departure_day_and_only_fresh_hints(st):
    _hint(st, (40, 45, 8300), (40, 46, 8100), (40, 47, 8200), (1, 5, 5000))    # 明天出發：來不及了
    assert _queue(st)[0] == [("Kiwi", 40, 46)]
    st.conn.execute("DELETE FROM kiwi_fares")
    _hint(st, (40, 45, 8100), hours=kf.STALE_HOURS + 1)
    assert _queue(st)[0] == []
    assert _queue(st, limits=False)[0] == []                             # 沒設門檻的線不用


def test_google_overrules_kiwi_for_three_days(st):
    """Kiwi 說 7,440、Google 上次查是 12,000：照 Google 的不急著重查，但三天後再確認一次（平常要七天）。"""
    _hint(st, (40, 45, 8000))
    _saw(st, 41, 46, 11000, days=0.5)                                    # 同月份還有更便宜的：不是看板最低，平常要七天
    _saw(st, 40, 45, 12000, days=2.9)
    assert _queue(st)[0] == []
    st.conn.execute("DELETE FROM observations WHERE price = 12000")
    st.conn.execute("DELETE FROM api_checks WHERE depart_date = ?", (_d(40),))
    _saw(st, 40, 45, 12000, days=3.1)
    assert _queue(st)[0] == [("Kiwi", 40, 45)]


# ---- 整輪 --------------------------------------------------------------------------

def _run(tmp_path, monkeypatch, *, kiwi):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
                   "routes:\n  - {origin: TPE, destination: NRT, absolute_threshold: 8000, sweep_alerts: true}\n",
                   encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers",
                        lambda *a, **k: [Offer(*NRT, _d(50), _d(55), 29999.0, "TWD", "MM", 0, "100")])
    sent, asked = [], []
    monkeypatch.setattr(runner_mod, "notify", lambda o, v, s=None, **k: sent.append(o.price) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.setattr(kf, "fetch", kiwi)

    def page(o, d, dep, ret):
        asked.append((dep, ret))
        return PAGE.format("7,700" if len(asked) == 1 else "19,999")      # 只有第一個查的日子便宜
    monkeypatch.setattr(bd, "fetch", page)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "k")
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    summary = runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW)
    return summary, sent, asked


PAGE = '<li aria-label="From {} New Taiwan dollars round trip total. Nonstop flight with Peach Aviation. Leaves"></li>'


def test_a_whole_run_checks_the_kiwi_day_on_google_and_alerts_with_the_google_price(tmp_path, monkeypatch, caplog):
    first = kf.windows(NOW)[0][0]
    dep, ret = first.isoformat(), (first + timedelta(days=5)).isoformat()
    with caplog.at_level(logging.INFO):
        summary, sent, asked = _run(tmp_path, monkeypatch,
                                    kiwi=lambda o, d, a, b: [_trip(dep, ret, 8200)] if a == first else [])
    assert asked[0] == (dep, ret) and sent == [7700.0] and (summary["kiwi"]["ok"], summary["kiwi"]["empty"]) == (1, 1)
    assert summary["brightdata"]["why"]["Kiwi"] == 1
    assert f"線索（Kiwi）TPE→NRT {dep}~{ret}：預估 7,626，Google 7,700" in caplog.text
    st = Store(str(tmp_path / "prices.db"))
    assert 8200.0 not in [r[0] for r in st.conn.execute("SELECT price FROM observations_all")]     # Kiwi 的價格不進價格資料
    st.close()


def test_the_run_goes_on_when_kiwi_breaks(tmp_path, monkeypatch, caplog):
    def broken(*a):
        raise RuntimeError("boom")
    summary, sent, asked = _run(tmp_path, monkeypatch, kiwi=broken)
    assert summary["kiwi"]["errors"] == 2 and asked and "Kiwi TPE→NRT：RuntimeError" in caplog.text


def test_the_log_says_when_a_hinted_page_failed_or_had_no_direct_flight(st, no_flights_page):
    plan = _plan(st)
    trip = (*NRT, _d(40), _d(45))
    assert plan.outcome(*trip) == "頁面失敗"
    _saw(st, 40, 45, 8000, days=1)
    plan.forget(*NRT)
    assert plan.outcome(*trip) == "頁面失敗"                              # 昨天查的不算這一輪的結果
    v = bd.Verifier(st, NOW, allowance=1, fetcher=lambda *a: no_flights_page)
    v.plan = plan
    v.check(*trip)
    assert plan.outcome(*trip) == "沒有直飛"
