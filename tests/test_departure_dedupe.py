"""同一條線 7 天內：同一出發日只發一次，除非再便宜 10%（2026-11-23）；出發日差 14 天以內（同一波便宜）也只發一次，
除非再便宜 5%（2027-01-01）。零真實 API。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
STAMP = NOW.isoformat(timespec="seconds")
CFG = {"defaults": {"currency": "twd"},
       "routes": [{"origin": "KHH", "destination": "FUK", "absolute_threshold": 7100,
                   "sweep_alerts": True}]}


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _alert(st, dep, ret, price, reason="absolute", days_ago=2, status="verified"):
    st.conn.execute(
        "INSERT INTO alerts (origin, destination, depart_date, return_date, price, reason, sent_at,"
        " carrier_signature, price_status) VALUES ('KHH','FUK',?,?,?,?,datetime('now', ?),'IT',?)",
        (dep, ret, price, reason, f"-{days_ago} days", status))
    st.conn.commit()


def _google(st, dep, ret, price):
    st.record(Offer("KHH", "FUK", dep, ret, price, "TWD", "IT", 0, "", source="google",
                    provider="brightdata"), observed_at=STAMP)


def _sweep(st, monkeypatch):
    sent = []
    monkeypatch.setattr(runner_mod, "notify",
                        lambda o, v, s, **k: sent.append((o.depart_date, o.return_date, o.price))
                        or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    runner_mod._sweep_alerts(st, CFG, NOW, line_budget=None)
    return sent


def test_a_different_return_on_the_same_departure_is_not_news(tmp_path, monkeypatch):
    """實例：KHH-FUK 11/25 出發，11/21 發過回程 12/02 的 6,781，11/23 又發回程 12/01 的 6,781。"""
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(5), _d(12), 6781.0)
    _google(st, _d(5), _d(11), 6781.0)
    assert _sweep(st, monkeypatch) == []


def test_10pct_cheaper_on_the_same_departure_is_sent(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(5), _d(12), 6781.0)
    _google(st, _d(5), _d(11), 6100.0)                       # 6,781 × 0.9 ＝ 6,103
    assert _sweep(st, monkeypatch) == [(_d(5), _d(11), 6100.0)]


def test_an_old_alert_does_not_block(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(9), _d(14), 6781.0, days_ago=8)            # 8 天前：過了 7 天
    _google(st, _d(9), _d(13), 6781.0)
    assert _sweep(st, monkeypatch) == [(_d(9), _d(13), 6781.0)]


@pytest.mark.parametrize("dep, price, told, sent", [
    (34, 6800, {}, False), (6, 6800, {}, False),             # 說過第 20 天出發的 6,800：前後差 14 天以內算同一波
    (35, 6800, {}, True), (5, 6800, {}, True),               # 差 15 天：另一波
    (25, 6461, {}, False), (25, 6460, {}, True),             # 再便宜 5% 就再說一次（6,800 × 0.95）
    (25, 6800, {"days_ago": 6}, False), (25, 6800, {"days_ago": 8}, True),                  # 超過一週的不算
    (25, 6800, {"reason": "seasonal"}, False), (25, 6800, {"reason": "big_drop"}, False),
    (25, 6800, {"reason": "full_drop"}, True), (25, 6800, {"reason": "new_low"}, True),     # 各算各的
    (25, 6800, {"status": "unverified"}, True),              # 快取價可能是假的：不能讓真的便宜票安靜一週
])
def test_the_same_wave_is_told_once_a_week(tmp_path, monkeypatch, dep, price, told, sent):
    """2026-12-30：桃園飛東京降價，一天 13 則，每個出發日一則。"""
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(20), _d(25), 6800.0, **told)
    _google(st, _d(dep), _d(dep + 4), float(price))
    assert _sweep(st, monkeypatch) == ([(_d(dep), _d(dep + 4), price)] if sent else [])


def test_one_sweep_tells_the_cheapest_trip_of_each_wave(tmp_path, monkeypatch):
    """一次查到好幾趟：先說最便宜的，不是日期最前面的；同價的說先出發的。"""
    st = Store(str(tmp_path / "p.db"))
    for dep, price in ((20, 7000), (22, 6700), (24, 6700), (26, 6900), (60, 7050), (61, 7049)):
        _google(st, _d(dep), _d(dep + 5), float(price))
    assert _sweep(st, monkeypatch) == [(_d(22), _d(27), 6700), (_d(61), _d(66), 7049)]


def test_buckets_new_low_and_full_service_are_separate(tmp_path):
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(5), _d(12), 6781.0, reason="absolute")
    _alert(st, _d(5), _d(12), 15000.0, reason="full_drop")
    assert st.departure_alert_floor("KHH", "FUK", _d(5), reason="big_drop") == 6781.0   # 一般理由共用
    assert st.departure_alert_floor("KHH", "FUK", _d(5), reason="full_drop") == 15000.0
    assert st.departure_alert_floor("KHH", "FUK", _d(5), reason="new_low") is None
    assert st.departure_alert_floor("KHH", "FUK", _d(6), reason="absolute") is None


def test_full_service_alerts_are_not_blocked_by_a_cheap_airline_alert(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _alert(st, _d(5), _d(10), 6781.0, reason="absolute")
    pstate = type("S", (), {"selected_price": 13000.0})()
    verdict = type("V", (), {"reason": "full_drop"})()
    offer = Offer("KHH", "FUK", _d(5), _d(10), 13000.0, "TWD", "CI", 0, "")
    assert runner_mod._told_nearby(st, offer, pstate, verdict) is False
    verdict.reason = "absolute"
    assert runner_mod._told_nearby(st, offer, pstate, verdict) is True
