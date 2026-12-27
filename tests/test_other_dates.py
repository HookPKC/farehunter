"""通知裡「同價位的其他日期」（other_dates）與它在通知裡的寫法。零真實 API。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import farehunter.runner as runner_mod                              # noqa: E402
from farehunter import other_dates as od                            # noqa: E402
from farehunter.analyzer import Verdict                             # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.notify import format_alert                          # noqa: E402
from farehunter.storage import Store                                # noqa: E402

_TODAY = datetime.now(timezone.utc).date()
NOW = datetime(_TODAY.year, _TODAY.month, _TODAY.day, 4, 17, tzinfo=timezone.utc)
FUK = ("KHH", "FUK")
SENT = (30, 33, 8000.0)      # 通知的那一趟：第 30 天出發、第 33 天回來、8,000


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


@pytest.fixture
def st(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    yield store
    store.close()


def _saw(st, dep, ret, price, *, hours=1.0, official=None, dest="FUK", fare_class="any"):
    """幾小時前巡檢查過這一趟（price=None＝沒有直飛）。"""
    at = (NOW - timedelta(hours=hours)).isoformat(timespec="seconds")
    if price is not None:
        st.record(Offer("KHH", dest, _d(dep), _d(ret), price, "TWD", "IT", 0, "", fare_class=fare_class,
                        source="google", provider="brightdata"), observed_at=at)
    st.record_api_check("brightdata", "KHH", dest, _d(dep), _d(ret), at, official=official)


def _legs(*trips):
    """官網單程價：(去程第幾天, 回程第幾天, 來回估價)，去回各一半。"""
    out = {}
    for dep, ret, total in trips:
        out[(*FUK, _d(dep))] = out[("FUK", "KHH", _d(ret))] = total / 2
    return out


def _find(st, legs=None, sent=SENT):
    got = od.find(st, legs or {}, NOW, *FUK, _d(sent[0]), _d(sent[1]), sent[2])
    return [((datetime.fromisoformat(x.depart).date() - NOW.date()).days, x.nights, x.price, x.estimated) for x in got]


def test_checked_trips_show_the_real_price_and_the_rest_an_official_estimate(st):
    _saw(st, 40, 44, 7980)
    assert _find(st, _legs((40, 44, 7500), (50, 55, 7600))) == [(50, 5, 7600, True), (40, 4, 7980, False)]


def test_only_prices_close_to_the_one_in_the_message_count(st):
    _saw(st, 40, 44, 8400), _saw(st, 41, 45, 8401)                     # 實價 +5% 以內
    assert _find(st, _legs((50, 55, 8160))) == [(50, 5, 8160, True), (40, 4, 8400, False)]
    assert _find(st, _legs((50, 55, 8162))) == [(40, 4, 8400, False)]   # 估價 +2% 以內：實價通常比估價高一點


def test_what_google_said_beats_the_estimate_until_the_official_fare_goes_up(st):
    _saw(st, 40, 44, 9500, official=7500)                              # 官網看起來便宜，但 Google 查過其實貴
    _saw(st, 60, 64, None)                                             # 查過沒有直飛
    assert _find(st, _legs((40, 44, 7500), (60, 64, 7500))) == []
    _saw(st, 50, 54, 7000, official=7000)
    assert _find(st, _legs((50, 54, 7200))) == [(50, 4, 7000, False)]   # 官網只漲不到 3%：實價還算數
    assert _find(st, _legs((50, 54, 7800))) == [(50, 4, 7800, True)]    # 漲了，用新的估價
    assert _find(st, _legs((50, 54, 9000))) == []                       # 漲太多就不列
    assert _find(st) == [(50, 4, 7000, False)]                          # 官網這輪抓不到：用查過的


def test_old_checks_other_routes_and_impossible_dates_are_left_out(st):
    _saw(st, 40, 44, 7000, hours=49)                                   # 兩天前的：便宜的多半已經沒了
    _saw(st, 41, 45, 7000, dest="OKA"), _saw(st, 42, 46, 7000, fare_class="full")
    _saw(st, 1, 5, 7000), _saw(st, 43, 44, 7000), _saw(st, 44, 55, 7000)   # 明天出發、住 1 晚、住 11 晚
    assert _find(st) == []
    _saw(st, 2, 4, 7000), _saw(st, 60, 70, 7100)
    assert _find(st) == [(2, 2, 7000, False), (60, 10, 7100, False)]


def test_one_line_per_departure_and_never_the_trip_itself(st):
    _saw(st, 30, 33, 7000), _saw(st, 30, 40, 7500)                     # 自己那趟不列；同一天出發、別的回程可以
    _saw(st, 50, 52, 7040), _saw(st, 50, 54, 7000), _saw(st, 50, 60, 6990)   # 差不到一百元：取接近 5 晚的
    _saw(st, 51, 56, 7600), _saw(st, 51, 60, 7200)                     # 差得多：取便宜的
    assert _find(st) == [(50, 4, 7000, False), (51, 9, 7200, False), (30, 10, 7500, False)]


def test_the_cheapest_few_come_first(st):
    for i, price in enumerate((7900, 7500, 7700, 7510, 7600, 7800)):
        _saw(st, 40 + i, 45 + i, price)
    got = _find(st)
    assert [x[2] for x in got] == [7500, 7510, 7600, 7700] and len(got) == od.LIMIT


# ---- 通知裡的寫法 ------------------------------------------------------------------

def _message(others, state="verified"):
    offer = Offer("KHH", "FUK", "2099-01-20", "2099-01-23", 7980.0, "TWD", "IT", 0, "", source="google")
    st = type("S", (), {"state": state, "selected_price": 7980.0, "selected_observed_at": NOW, "reference_price": 9000.0,
                        "reference_observed_at": NOW, "conflict_percentage": 13.0})
    return format_alert(offer, Verdict(True, "absolute", "7,980 TWD <= 門檻 8,000"), st, others)


def test_the_message_lists_the_other_dates_after_the_link():
    guess = od.OtherDate("2099-01-13", "2099-01-16", 7598.4, True)
    real = od.OtherDate("2099-01-06", "2099-01-12", 7980.0, False)
    text, plain = _message([guess, real]), _message([])
    assert text == plain + ("\n\n同價位或更便宜的其他日期（「約」是官網估價）:\n"
                            "・1/13（二）–1/16（五）3 晚 約 7,600\n"
                            "・1/6（二）–1/12（一）6 晚 7,980")
    assert "其他日期" not in plain and plain.splitlines()[-1].startswith("立即比價: https://")
    assert "官網估價" not in _message([real])                            # 沒有估價就不用解釋「約」


def test_every_channel_gets_the_whole_message(monkeypatch):
    from farehunter import notify as notify_mod
    got = []
    monkeypatch.setattr(notify_mod, "send_telegram", lambda text, **k: got.append(text) or True)
    monkeypatch.setattr(notify_mod, "send_line", lambda text, **k: got.append(text) or True)
    offer = Offer("KHH", "FUK", "2099-01-20", "2099-01-23", 7980.0, "TWD", "IT", 0, "", source="google")
    st = type("S", (), {"state": "verified", "selected_price": 7980.0, "selected_observed_at": NOW})
    others = [od.OtherDate("2099-01-06", "2099-01-12", 7980.0, False)]
    assert notify_mod.notify(offer, Verdict(True, "absolute", "x"), st, others=others) == ["telegram", "line"]
    assert len(got) == 2 and got[0] == got[1] and got[0].endswith("・1/6（二）–1/12（一）6 晚 7,980")


def test_unverified_messages_stay_as_they_were():
    real = od.OtherDate("2099-01-06", "2099-01-12", 7980.0, False)
    for state in ("conflict", "unverified"):
        assert _message([real], state) == _message([], state)


# ---- 接在巡檢警報上 -----------------------------------------------------------------

CFG = {"defaults": {}, "routes": [{"origin": "KHH", "destination": "FUK", "absolute_threshold": 8000,
                                   "sweep_alerts": True}]}


def _alerts(st, monkeypatch, legs):
    sent = []
    monkeypatch.setattr(runner_mod, "notify", lambda o, v, s, **k: sent.append((o, k["others"])) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    runner_mod._sweep_alerts(st, CFG, NOW, line_budget=None, legs=legs)
    return sent


def test_sweep_alerts_carry_the_other_dates(st, monkeypatch):
    _saw(st, 30, 33, 7900, hours=0)
    (offer, others), = _alerts(st, monkeypatch, _legs((40, 45, 7700)))
    assert offer.price == 7900 and others == [od.OtherDate(_d(40), _d(45), 7700.0, True)]


def test_the_alert_goes_out_even_if_the_other_dates_cannot_be_worked_out(st, monkeypatch, caplog):
    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner_mod.other_dates, "find", broken)
    _saw(st, 30, 33, 7900, hours=0)
    (_, others), = _alerts(st, monkeypatch, None)
    assert others == [] and "通知照發" in caplog.text
