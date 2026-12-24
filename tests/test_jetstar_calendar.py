"""捷星官網票價（jetstar_calendar）的測試。零真實 API：一律注入假的 fetcher／session。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import jetstar_calendar as jc                       # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

#: conftest 每個測試都把 jc.fetch 換成一律失敗；要測抓取本身就用這個原本的
REAL_FETCH = jc.fetch
NOW = datetime(2026, 12, 25, 6, 17, tzinfo=timezone.utc)
OKA = ("KHH", "OKA")


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _flight(price, sold=False, stops=0):
    return {"price": price, "soldOut": sold, "stopCount": stops}


def _body(o, d, days, cur="TWD"):
    """days：{幾天後: [航班]}。形狀同 2026-12-24 實測的回應。"""
    return [{"currencyCode": cur, "routes": {f"{o}{d}".lower(): {
        "flights": {_d(n).replace("-", ""): rows for n, rows in days.items()}}}}]


# ---- 解析 --------------------------------------------------------------------------

def test_parse_takes_the_cheapest_nonstop_seat_of_each_day():
    body = _body(*OKA, {10: [_flight(3180), _flight(2730), _flight(2000, sold=True), _flight(1500, stops=1)],
                        11: [_flight(2730, sold=True)], 12: [], 13: None, 14: [_flight(None)]})
    assert jc.parse(body, *OKA) == {_d(10): 2730.0}


def test_parse_converts_yen_and_skips_unknown_currencies():
    back = _body("OKA", "KHH", {15: [_flight(12990)]}, cur="JPY")
    assert jc.parse(back, "OKA", "KHH") == {_d(15): pytest.approx(12990 * jc.TWD_PER["JPY"])}
    assert jc.parse(_body(*OKA, {10: [_flight(80)]}, cur="AUD"), *OKA) == {}


@pytest.mark.parametrize("junk", [[], ["x"], [{}], [None], [{"currencyCode": "TWD", "routes": None}],
                                  [{"currencyCode": "TWD", "routes": {"khhoka": {"flights": {"bad": [_flight(1)]}}}}]])
def test_parse_of_an_unexpected_shape_is_empty(junk):
    assert jc.parse(junk, *OKA) == {}


# ---- 抓取 --------------------------------------------------------------------------

class _Session:
    def __init__(self, status=200, body=None, exc=None):
        self.status_code, self.body, self.exc, self.calls = status, body, exc, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return self

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body


def test_fetch_asks_for_one_direction_with_fees_included():
    s = _Session(body=[{"currencyCode": "TWD"}])
    assert REAL_FETCH(*OKA, _d(2), _d(180), session=s) == [{"currencyCode": "TWD"}]
    (url, kw), = s.calls
    p = kw["params"]
    assert url == jc.API_URL and (p["departures"], p["arrivals"], p["from"], p["end"]) == (*OKA, _d(2), _d(180))
    assert p["includeFees"] == "true" and "farehunter" in kw["headers"]["User-Agent"]


def test_a_direction_without_any_schedule_is_empty_not_an_error():
    """2026-12-24：OKA→KHH 查四月以後回 409 Conflict，因為班表只到三月底，不是限速。"""
    assert REAL_FETCH("OKA", "KHH", _d(100), _d(130), session=_Session(status=409)) == []


@pytest.mark.parametrize("session, text", [
    (_Session(status=503), "HTTP 503"), (_Session(body=None), "not JSON"), (_Session(body={"a": 1}), "shape"),
    (_Session(exc=requests.ReadTimeout("https://...")), "transport: ReadTimeout")])
def test_fetch_errors_are_short(session, text):
    with pytest.raises(jc.JetstarError, match=text):
        REAL_FETCH(*OKA, _d(2), _d(180), session=session)


# ---- 收集 --------------------------------------------------------------------------

def test_collect_covers_only_the_routes_jetstar_flies_both_ways():
    asked = []

    def fake(o, d, start, end):
        asked.append((o, d, start, end))
        return _body(o, d, {20: [_flight(3000)]})
    legs, stats = jc.collect([OKA, ("KHH", "CTS"), ("TPE", "NRT"), OKA], NOW, fetcher=fake)
    assert [a[:2] for a in asked] == [OKA, ("OKA", "KHH"), ("TPE", "NRT"), ("NRT", "TPE")]
    assert {a[2:] for a in asked} == {(_d(jc.MIN_LEAD_DAYS), _d(jc.HORIZON_DAYS))}
    assert legs[(*OKA, _d(20))] == 3000.0 and stats == {"requests": 4, "ok": 4, "legs": 4, "errors": 0}


def test_one_failing_direction_keeps_the_rest():
    def flaky(o, d, start, end):
        if o == "OKA":
            raise jc.JetstarError("HTTP 503")
        if o == "NRT":
            raise RuntimeError("bug")
        return _body(o, d, {20: [_flight(3000)]})
    legs, stats = jc.collect([OKA, ("TPE", "NRT")], NOW, fetcher=flaky)
    assert set(legs) == {(*OKA, _d(20)), ("TPE", "NRT", _d(20))}
    assert (stats["ok"], stats["errors"]) == (2, 2)


# ---- runner ------------------------------------------------------------------------

def _run(tmp_path, monkeypatch, jet_fetch, route=OKA):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
                   f"routes:\n  - origin: {route[0]}\n    destination: {route[1]}\n    absolute_threshold: 5000\n",
                   encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers",
                        lambda *a, **k: [Offer(*route, _d(50), _d(55), 9999.0, "TWD", "IT", 0, "100")])
    monkeypatch.setattr(runner_mod, "notify", lambda *a, **k: ["line"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "k")
    asked = []
    monkeypatch.setattr(bd, "fetch", lambda o, d, dep, ret, **k: asked.append((dep, ret)) or (
        '<li aria-label="From 9,000 New Taiwan dollars round trip total. Nonstop flight with Jetstar. L"></li>'))
    monkeypatch.setattr(jc, "fetch", jet_fetch)
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    return runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW), asked


def test_the_sweep_starts_with_jetstars_cheapest_days_even_when_tigerair_is_down(tmp_path, monkeypatch):
    def fake(o, d, start, end):
        return _body(o, d, {20: [_flight(2700)], 25: [_flight(2700)], 40: [_flight(9000)]})
    summary, asked = _run(tmp_path, monkeypatch, fake)
    assert summary["jetstar"]["ok"] == 2 and summary["tigerair"]["errors"] == 2
    assert asked[0] == (_d(20), _d(25))
    st = Store(str(tmp_path / "prices.db"))                    # 官網價絕不進價格資料
    assert st.conn.execute("SELECT COUNT(*) FROM observations WHERE price < 6000").fetchone()[0] == 0


def test_a_broken_jetstar_does_not_stop_the_run(tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("bug")
    summary, asked = _run(tmp_path, monkeypatch, boom)
    assert summary["jetstar"]["errors"] == 2 and summary["health"] is not None and asked


def test_routes_jetstar_does_not_fly_cost_nothing(tmp_path, monkeypatch):
    calls = []
    summary, _ = _run(tmp_path, monkeypatch, lambda *a: calls.append(a) or [], route=("KHH", "CTS"))
    assert calls == [] and summary["jetstar"]["requests"] == 0
