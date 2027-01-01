"""傳統航空特價警報（full_fares、runner._full_alerts）與每日摘要的傳統航空段落。零真實 API。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import daily_digest as dd                           # noqa: E402
from farehunter import full_fares as ff                             # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 12, 2, 0, 17, tzinfo=timezone.utc)             # 台灣 12/02 08:17
STAMP = NOW.isoformat(timespec="seconds")
ROUTES = [{"origin": "KHH", "destination": "OKA", "absolute_threshold": 5000},
          {"origin": "KHH", "destination": "NGO", "absolute_threshold": 7700}]
ON = {"defaults": {"currency": "twd", "full_alerts": True}, "routes": ROUTES}
OFF = {"defaults": {"currency": "twd", "full_alerts": False}, "routes": ROUTES}


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _store(tmp_path):
    return Store(str(tmp_path / "prices.db"))


def _full(st, price, dep=30, nights=5, carriers="CI", hours_ago=0, o="KHH", d="OKA",
          fare_class="full", provider="brightdata"):
    at = (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    st.record(Offer(o, d, _d(dep), _d(dep + nights), price, "TWD", carriers, 0, "",
                    fare_class=fare_class, source="google", provider=provider), observed_at=at)


def _season(st, full=10000.0, lcc=7000.0, full_n=12, lcc_n=12):
    """近幾天查過出發日 22 天後起的：傳統航空 full（full_n 趟）、廉航 lcc（lcc_n 趟）。"""
    for i in range(max(full_n, lcc_n)):
        if i < full_n:
            _full(st, full, dep=22 + i, hours_ago=6 * (i + 1))
        if i < lcc_n:
            _full(st, lcc, dep=22 + i, hours_ago=6 * (i + 1), fare_class="any", carriers="IT")


def _run(st, monkeypatch, cfg=ON, legs=None):
    sent = []
    monkeypatch.setattr(runner_mod, "notify", lambda o, v, s, **k: sent.append((o, v, s, k["others"])) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    n = runner_mod._full_alerts(st, cfg, NOW, None, legs)
    assert n == len(sent)
    return sent


def _prices(sent):
    return [o.price for o, *_ in sent]


def test_a_cheap_full_service_fare_is_sent_as_verified(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0)
    (o, v, state, _), = _run(st, monkeypatch)
    assert (o.origin, o.destination, o.price, o.fare_class, v.reason, state.state) == (
        "KHH", "OKA", 8700.0, "full", "full_drop", "verified")
    assert v.detail == ("傳統航空特價：8,700 TWD，比前後 14 天出發的傳統航空平常價 10,000 便宜 13%，"
                        "比廉航平常價 7,000 貴 1,700（廉航多半不含託運行李）")
    row = st.conn.execute("SELECT reason, price_status, carrier_signature FROM alerts").fetchone()
    assert tuple(row) == ("full_drop", "verified", "CI")


@pytest.mark.parametrize("price, lcc, ok", [
    (8800, 7000, True), (8801, 7000, False),                   # 比傳統航空平常價便宜 12%
    (8800, 5800, True), (8800, 5799, False),                   # 最多比廉航平常價貴 3,000
])
def test_both_limits(tmp_path, monkeypatch, price, lcc, ok):
    st = _store(tmp_path)
    _season(st, lcc=float(lcc))
    _full(st, float(price))
    assert _prices(_run(st, monkeypatch)) == ([price] if ok else [])


def test_it_has_to_be_among_the_cheapest_tenth(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8000.0, dep=40, hours_ago=30)                    # 同期已經查過更便宜的
    _full(st, 8700.0)
    assert _run(st, monkeypatch) == []


def test_days_when_only_full_service_flies_do_not_count_as_budget_fares(tmp_path, monkeypatch):
    """廉航沒飛的日子，「全場最低」就是傳統航空：算進去的話，廉航平常價會被拉高。"""
    st = _store(tmp_path)
    _season(st, lcc=5000.0)
    for i in range(20):
        _full(st, 9900.0, dep=22 + i, nights=4, hours_ago=6 * (i + 1), fare_class="any", carriers="BR")
    _full(st, 8700.0)
    assert _run(st, monkeypatch) == []


def test_the_budget_side_falls_back_to_official_fares(tmp_path, monkeypatch):
    """查過的廉航不到 10 趟：用虎航、捷星官網每一種去回組合的估價，通知寫「約」。官網也不夠就不判斷。"""
    st = _store(tmp_path)
    _season(st, lcc=100.0, lcc_n=9)
    _full(st, 8700.0)
    assert _run(st, monkeypatch) == []

    def legs(days):
        return {k: 3520.0 for i in days for k in (("KHH", "OKA", _d(i)), ("OKA", "KHH", _d(i)))}
    assert _run(st, monkeypatch, legs=legs(range(25, 31))) == []                       # 只湊得出 6 種
    (_, v, *_), = _run(st, monkeypatch, legs=legs(range(20, 45)))
    assert "比廉航平常價 約 7,000 貴 1,700" in v.detail


def test_routes_with_too_little_history_are_not_judged(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st, full_n=9)
    _full(st, 8700.0)
    assert _run(st, monkeypatch) == []
    _full(st, 10000.0, dep=33, hours_ago=30)                   # 湊到 10 趟
    assert _prices(_run(st, monkeypatch)) == [8700.0]


def test_the_same_season_is_told_once_in_two_weeks(tmp_path, monkeypatch):
    """最低票價常常好幾週都有：同一條線、差不多時間出發的只說一次，除非再便宜 5%；別的季節另外算。"""
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0, dep=30)
    _full(st, 8600.0, dep=33)                                  # 同一輪：先發最便宜的
    assert _prices(_run(st, monkeypatch)) == [8600.0]
    _full(st, 8300.0, dep=28)                                  # 只再便宜 3.5%
    assert _run(st, monkeypatch) == []
    _full(st, 8170.0, dep=26)                                  # 再便宜 5%
    assert _prices(_run(st, monkeypatch)) == [8170.0]
    for i in range(12):
        _full(st, 10000.0, dep=80 + i, hours_ago=6 * (i + 1))
        _full(st, 7000.0, dep=80 + i, hours_ago=6 * (i + 1), fare_class="any", carriers="IT")
    _full(st, 8700.0, dep=85)
    assert _prices(_run(st, monkeypatch)) == [8700.0]
    st.conn.execute("UPDATE alerts SET sent_at = datetime('now', '-13 days')")
    assert _run(st, monkeypatch) == []                         # 傳統航空的價格穩定，隔兩週才再說（廉航是 7 天）
    st.conn.execute("UPDATE alerts SET sent_at = datetime('now', '-15 days')")
    assert _prices(_run(st, monkeypatch)) == [8300.0]          # 兩週後可以再說（8,170、8,600、8,700 那幾趟 30 天內不重發）


def test_a_budget_airline_alert_does_not_silence_it(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0)
    st.record_alert("KHH", "OKA", _d(33), 5000.0, "seasonal", return_date=_d(38), carrier_signature="IT", price_status="verified")
    assert _prices(_run(st, monkeypatch)) == [8700.0]


def test_other_dates_at_the_same_price_are_listed(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0, dep=30)
    _full(st, 8750.0, dep=30, nights=6)                        # 同一天出發：不算「其他日期」
    _full(st, 9100.0, dep=60, hours_ago=5)                     # 差 5% 以內
    _full(st, 8900.0, dep=61, hours_ago=71), _full(st, 9000.0, dep=61, nights=4, hours_ago=5)   # 同一天取便宜的
    _full(st, 9200.0, dep=62, hours_ago=5)                     # 貴太多
    _full(st, 8000.0, dep=63, hours_ago=80)                    # 三天前查的，不算數了
    _full(st, 7000.0, dep=64, hours_ago=5, fare_class="any", carriers="IT")                     # 廉航不列
    _full(st, 9050.0, dep=66)                                  # 同一輪剛查到的也列
    (*_, others), = _run(st, monkeypatch)
    assert [(x.depart, x.price, x.estimated) for x in others] == [
        (_d(61), 8900.0, False), (_d(66), 9050.0, False), (_d(60), 9100.0, False)]
    for i in range(5):
        _full(st, 8900.0, dep=67 + i, hours_ago=5)
    assert len(ff.others(st, NOW, "KHH", "OKA", _d(30), 8700.0)) == 4


def test_no_dearer_than_budget_reads_naturally():
    deal = ff.Deal(usual=10000.0, lcc=8700.0, lcc_estimated=False, window_days=14)
    assert "不比廉航平常價 8,700 貴（" in deal.detail(8700.0, "TWD") and "不比廉航平常價 8,700 貴（" in deal.detail(8000.0, "TWD")


def test_the_daily_serpapi_snapshot_counts_too(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0, hours_ago=0.5, provider="serpapi")
    assert _prices(_run(st, monkeypatch)) == [8700.0]


def test_the_switch_off_never_alerts(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0)
    assert _run(st, monkeypatch, cfg=OFF) == []
    assert _run(st, monkeypatch, cfg={"routes": ROUTES}) == []           # 沒寫開關也當關
    assert st.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0


def test_cheap_airline_rows_and_out_of_range_trips_are_ignored(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 4000.0, fare_class="any", carriers="IT")         # 廉航那一列不算
    _full(st, 8000.0, nights=14)                               # 住 14 晚
    _full(st, 8000.0, dep=1, nights=3)                         # 明天出發
    assert _run(st, monkeypatch) == []


def test_the_same_trip_is_not_sent_twice(tmp_path, monkeypatch):
    st = _store(tmp_path)
    _season(st)
    _full(st, 8700.0)
    assert len(_run(st, monkeypatch)) == 1 and _run(st, monkeypatch) == []


def test_the_run_hands_over_official_fares(tmp_path, monkeypatch):
    """整輪：廉航行情不夠時要用的官網票價，主流程要傳進來。"""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n  full_alerts: true\n"
                   "routes:\n  - {origin: KHH, destination: OKA, absolute_threshold: 5000}\n", encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers", lambda *a, **k: [Offer("KHH", "OKA", _d(50), _d(55), 19999.0, "TWD", "IT", 0, "100")])
    monkeypatch.setattr(runner_mod, "notify", lambda *a, **k: ["line"])
    monkeypatch.setattr(runner_mod.tigerair_calendar, "collect", lambda *a: ({("KHH", "OKA", _d(30)): 4000.0}, {}))
    got = []
    monkeypatch.setattr(runner_mod, "_full_alerts", lambda *a: got.append(a[-1]) or 0)
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW)
    assert ("KHH", "OKA", _d(30)) in got[0]


# ---- 每日摘要的傳統航空段落 ---------------------------------------------------------

def test_digest_lists_full_service_lows_sorted_by_price(tmp_path):
    st = _store(tmp_path)
    _full(st, 9002.0, carriers="JX", hours_ago=1)
    _full(st, 9314.0, carriers="JX", hours_ago=24 * 8)          # 上週
    _full(st, 12547.0, carriers="UA", hours_ago=2, d="NGO")
    text = dd.build(st, ROUTES, NOW)
    lines = text.splitlines()
    i = lines.index("傳統航空最低（華航、長榮、星宇等）")
    m30, m35 = dd._md(_d(30)), dd._md(_d(35))
    assert lines[i + 1] == f"KHH-OKA 9,002　{m30}–{m35} 星宇航空（上週 9,314，↓3%）"
    assert lines[i + 2].startswith("KHH-NGO 12,547") and "聯合航空" in lines[i + 2]


def test_digest_omits_the_section_without_full_service_data(tmp_path):
    st = _store(tmp_path)
    _full(st, 5000.0, fare_class="any", carriers="IT", hours_ago=1)
    assert "傳統航空最低" not in dd.build(st, ROUTES, NOW)
