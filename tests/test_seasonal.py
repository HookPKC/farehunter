"""同期低價（seasonal）與大跌的價格上限（ADR 0006，2026-12-23）。零真實 API。"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import farehunter.runner as runner_mod                              # noqa: E402
from farehunter import seasonal                                     # noqa: E402
from farehunter.analyzer import evaluate                            # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.notify import format_alert                          # noqa: E402
from farehunter.storage import Store                                # noqa: E402

# 台灣中午：前後一小時都在同一個台灣日期，「每天幾則」的測試才不會隨執行時間變
_TODAY = datetime.now(timezone.utc).date()
NOW = datetime(_TODAY.year, _TODAY.month, _TODAY.day, 4, 17, tzinfo=timezone.utc)
STAMP = NOW.isoformat(timespec="seconds")
RULE = {"quantile": 0.10, "below_median": 0.88, "max_ratio": 1.25, "window_days": 14,
        "lookback_days": 14, "min_samples": 10, "per_route_daily": 1}
CFG = {"defaults": {"currency": "twd", "seasonal": RULE},
       "routes": [{"origin": "KHH", "destination": "KIX", "absolute_threshold": 8000,
                   "sweep_alerts": True},
                  {"origin": "KHH", "destination": "NGO", "absolute_threshold": 7700,
                   "sweep_alerts": True}]}
#: 12 趟：最便宜 9,100、中位數 11,000 → 固定門檻 8,000 時上限是 9,100（9,680、10,000 都比它高）
SEASON = [9100.0, 10500.0] + [11000.0] * 10


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _at(**ago):
    return (NOW - timedelta(**ago)).isoformat(timespec="seconds")


def _google(st, dest, dep, ret, price, carriers="IT", provider="brightdata", at=STAMP, stops=0,
            fare_class="any"):
    st.record(Offer("KHH", dest, dep, ret, price, "TWD", carriers, stops, "", fare_class=fare_class,
                    source="google", provider=provider), observed_at=at)


def _season(st, prices, dest="KIX", first=30):
    """同期行情：從第 first 天起每天一趟、住 5 晚，3 天前查到的。"""
    for i, p in enumerate(prices):
        _google(st, dest, _d(first + i), _d(first + i + 5), p, at=_at(days=3))


def _run(st, monkeypatch, cfg=CFG, now=NOW):
    sent = []
    monkeypatch.setattr(runner_mod, "notify",
                        lambda o, v, s, **k: sent.append((o, v, s)) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    runner_mod._sweep_alerts(st, cfg, now, line_budget=None)
    return sent


def _what(sent):
    return [(o.destination, o.depart_date, o.price, v.reason) for o, v, _ in sent]


# ---- 門檻計算 ------------------------------------------------------------------

def test_the_limit_is_the_strictest_of_the_three_conditions():
    rule = seasonal.Rule()
    assert seasonal.threshold(SEASON, 8000, rule).limit == 9100           # 最便宜一成
    assert seasonal.threshold(SEASON, 7000, rule).limit == 8750           # 固定門檻 × 1.25
    assert seasonal.threshold([9900.0] + [11000.0] * 11, 8000, rule).limit == 9680   # 中位數 × 0.88
    level = seasonal.threshold(SEASON, 8000, rule)
    assert (level.median, level.samples) == (11000.0, 12)


def test_the_cheapest_tenth_of_a_bigger_season_is_not_just_the_minimum():
    prices = [8100.0, 8300.0, 8400.0] + [12000.0] * 27            # 30 趟：最便宜 3 趟
    assert seasonal.threshold(prices, 7700, seasonal.Rule()).limit == 8400


def test_nothing_to_add_when_too_few_trips_or_the_fixed_threshold_already_covers_it():
    assert seasonal.threshold(SEASON[:9], 8000, seasonal.Rule()) is None
    assert seasonal.threshold(SEASON, 9100, seasonal.Rule()) is None
    # 整段日期同一個價（TPE-NRT 8 月底整段 7,909）：最便宜一成就是平常價，不算好價
    assert seasonal.threshold([7909.0] * 20, 7800, seasonal.Rule()) is None


def test_the_rule_is_off_without_config_and_ignores_unknown_keys(caplog):
    assert seasonal.rule_from({}) is None
    assert seasonal.rule_from({"seasonal": False}) is None
    assert seasonal.rule_from({"seasonal": True}) == seasonal.Rule()
    got = seasonal.rule_from({"seasonal": {"quantile": 0.2, "below_medain": 0.5}})
    assert got == seasonal.Rule(quantile=0.2)
    assert "below_medain" in caplog.text


# ---- 同期行情的查詢 --------------------------------------------------------------

def test_the_season_uses_the_latest_price_of_each_comparable_trip(tmp_path):
    st = Store(str(tmp_path / "p.db"))
    _google(st, "KIX", _d(30), _d(35), 9000.0, at=_at(days=5))              # 舊價
    _google(st, "KIX", _d(30), _d(35), 9900.0, at=_at(days=2))              # 同一趟的最新價
    _google(st, "KIX", _d(30), _d(35), 9700.0, "TW", at=_at(days=2))        # 同一次查到更便宜的
    _google(st, "KIX", _d(44), _d(54), 10000.0, at=_at(days=1))             # 邊界：後 14 天、住 10 晚
    _google(st, "KIX", _d(16), _d(21), 11000.0, provider="serpapi", at=_at(days=14))  # 前 14 天
    # 以下都不算：
    _google(st, "KIX", _d(45), _d(50), 1.0, at=_at(days=1))                 # 出發日差 15 天
    _google(st, "KIX", _d(31), _d(42), 2.0, at=_at(days=1))                 # 住 11 晚
    _google(st, "KIX", _d(32), _d(37), 3.0, at=_at(days=15))                # 太久以前查的
    _google(st, "KIX", _d(33), _d(38), 4.0, at=STAMP)                       # 正在判斷的這一刻
    _google(st, "KIX", _d(34), _d(39), 5.0, stops=1, at=_at(days=1))
    _google(st, "KIX", _d(35), _d(40), 6.0, fare_class="full", at=_at(days=1))
    st.record(Offer("KHH", "KIX", _d(36), _d(41), 7.0, "TWD", "IT", 0, ""), observed_at=_at(days=1))  # 快取
    _google(st, "NGO", _d(30), _d(35), 8.0, at=_at(days=1))                 # 別條線
    got = st.recent_trip_prices("KHH", "KIX", _d(16), _d(44), _at(days=14), STAMP, 2, 10)
    assert sorted(got) == [9700.0, 10000.0, 11000.0]


def test_departures_that_were_too_close_when_checked_do_not_count(tmp_path):
    st = Store(str(tmp_path / "p.db"))
    _google(st, "KIX", _d(1), _d(6), 5000.0, at=_at(hours=1))               # 查的時候明天就出發
    _google(st, "KIX", _d(3), _d(8), 6000.0, at=_at(hours=1))
    assert st.recent_trip_prices("KHH", "KIX", _d(0), _d(10), _at(days=1), STAMP, 2, 10) == [6000.0]


# ---- 巡檢警報 --------------------------------------------------------------------

def test_cheap_for_its_season_is_sent_although_it_is_above_the_fixed_threshold(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _google(st, "KIX", _d(40), _d(47), 8944.0, "AK")
    sent = _run(st, monkeypatch)
    assert _what(sent) == [("KIX", _d(40), 8944.0, "seasonal")]
    offer, verdict, state = sent[0]
    assert state.state == "verified"
    assert "觸發: 同期低價：8,944 TWD，比出發日前後 14 天的中位數 11,000 低 19%（共比 12 趟）" in \
        format_alert(offer, verdict, state)
    assert [tuple(r) for r in st.conn.execute("SELECT price, reason, price_status FROM alerts")] == \
        [(8944.0, "seasonal", "verified")]


def test_an_ordinary_price_for_its_season_is_not_sent(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _google(st, "KIX", _d(40), _d(47), 9101.0)                              # 比最便宜一成貴 1 元
    assert _run(st, monkeypatch) == []


def test_a_peak_season_low_above_the_ceiling_is_not_sent(tmp_path, monkeypatch):
    """春節出發：11,945 是同期裡最便宜的，但比固定門檻 × 1.25 貴，實際價格不低。"""
    st = Store(str(tmp_path / "p.db"))
    _season(st, [12000.0, 14000.0] + [16000.0] * 10)
    _google(st, "KIX", _d(40), _d(47), 11945.0)
    assert _run(st, monkeypatch) == []


def test_the_price_being_judged_is_not_part_of_its_own_season(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON[:9])                                                  # 只有 9 趟
    _google(st, "KIX", _d(40), _d(47), 8944.0)                               # 第 10 趟是自己
    assert _run(st, monkeypatch) == []


def test_off_unless_configured(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _google(st, "KIX", _d(40), _d(47), 8944.0)
    cfg = {"defaults": {"currency": "twd", "seasonal": False}, "routes": CFG["routes"]}
    assert _run(st, monkeypatch, cfg=cfg) == []


def test_one_per_route_per_day_starting_with_the_best(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _season(st, SEASON, dest="NGO")
    _google(st, "KIX", _d(38), _d(43), 9000.0)                               # 日期在前、但沒那麼便宜
    _google(st, "KIX", _d(40), _d(47), 8700.0)
    _google(st, "NGO", _d(40), _d(47), 9000.0)                               # 別條線各算各的
    # 先發便宜比例最大的：8,700／11,000 比 9,000／11,000 低，所以大阪排前面，9,000 那趟今天不發
    assert _what(_run(st, monkeypatch)) == [
        ("KIX", _d(40), 8700.0, "seasonal"), ("NGO", _d(40), 9000.0, "seasonal")]
    later = NOW + timedelta(hours=1)
    _google(st, "KIX", _d(36), _d(41), 8100.0, at=later.isoformat(timespec="seconds"))
    assert _run(st, monkeypatch, now=later) == []                            # 今天已經發過一則
    midnight_tw = NOW.astimezone(timezone(timedelta(hours=8))).replace(hour=0, minute=0, second=0)
    st.conn.execute("UPDATE alerts SET sent_at=?",
                    ((midnight_tw - timedelta(minutes=1)).astimezone(timezone.utc)
                     .strftime("%Y-%m-%d %H:%M:%S"),))
    assert _what(_run(st, monkeypatch, now=later)) == [("KIX", _d(36), 8100.0, "seasonal")]


def test_fixed_threshold_alerts_are_not_limited(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    for i, price in enumerate((7900.0, 7800.0, 7700.0)):
        _google(st, "KIX", _d(38 + i), _d(43 + i), price)
    _google(st, "KIX", _d(42), _d(48), 9000.0)
    assert [w[3] for w in _what(_run(st, monkeypatch))] == ["absolute"] * 3 + ["seasonal"]


def test_dedupe_is_shared_with_the_other_reasons(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    st.record_alert("KHH", "KIX", _d(40), 9000.0, "big_drop", return_date=_d(47), carrier_signature="IT",
                    price_source="google", price_status="verified")
    _google(st, "KIX", _d(40), _d(47), 8944.0)
    assert _run(st, monkeypatch) == []


def test_the_same_departure_is_one_message_whatever_the_reason(tmp_path, monkeypatch):
    """同一出發日、回程不同：7 天內大跌發過 → 同期低價不再發；同期低價發過 → 門檻類也不再發。"""
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    st.record_alert("KHH", "KIX", _d(40), 9000.0, "big_drop", return_date=_d(46), carrier_signature="IT",
                    price_source="google", price_status="verified")
    _google(st, "KIX", _d(40), _d(47), 8944.0)
    assert _run(st, monkeypatch) == []
    st.record_alert("KHH", "KIX", _d(41), 8700.0, "seasonal", return_date=_d(46), carrier_signature="IT",
                    price_source="google", price_status="verified")
    _google(st, "KIX", _d(41), _d(47), 7950.0)                               # 沒有再便宜 10%
    assert _run(st, monkeypatch) == []
    later = NOW + timedelta(hours=1)
    _google(st, "KIX", _d(41), _d(47), 7800.0, at=later.isoformat(timespec="seconds"))
    assert _what(_run(st, monkeypatch, now=later)) == [("KIX", _d(41), 7800.0, "absolute")]


# ---- 大跌的價格上限 ----------------------------------------------------------------

def _offer(price):
    return Offer("KHH", "NRT", _d(40), _d(45), price, "TWD", "IT", 0, "")


def test_big_drop_needs_to_be_under_the_ceiling():
    route = {"n": 900, "min": 5000, "avg": 20000, "median": 20000}
    date_ = {"n": 60, "min": 11000, "avg": 20000, "median": 20000}
    kw = dict(date_stats=date_, absolute_threshold=7500, drop_pct=35, min_history=20)
    assert evaluate(_offer(11945.0), route, **kw).reason == "big_drop"                    # 沒設上限
    assert not evaluate(_offer(11945.0), route, drop_max_price=9375, **kw).is_deal
    assert evaluate(_offer(9375.0), route, drop_max_price=9375, **kw).reason == "big_drop"


def test_the_ceiling_comes_from_the_route_threshold():
    assert runner_mod._drop_ceiling({"absolute_threshold": 7500, "drop_max_ratio": 1.25}) == 9375
    assert runner_mod._drop_ceiling({"absolute_threshold": 7500}) is None
    assert runner_mod._drop_ceiling({"drop_max_ratio": 1.25}) is None


def _run_cache(tmp_path, monkeypatch, price, extra=""):
    """整條主流程：快取裡 _d(40) 出發平常 20,000（該日 25 筆），這輪看到 price。沒有 Google 金鑰。"""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
                   f"  drop_pct: 35\n  min_history: 20\n{extra}"
                   "routes:\n  - origin: KHH\n    destination: NRT\n    absolute_threshold: 7500\n",
                   encoding="utf-8")
    db = tmp_path / "prices.db"
    st = Store(str(db))
    for i in range(25):
        st.record(_offer(20000.0), observed_at=_at(days=1, hours=i))
    st.record(Offer("KHH", "NRT", _d(60), _d(65), 5000.0, "TWD", "IT", 0, ""), observed_at=_at(days=1))
    st.close()                                                               # 別的日子有更低價 → 不是史上最低
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None,
                                       "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers", lambda *a, **k: [_offer(price)])
    sent = []
    monkeypatch.setattr(runner_mod, "notify", lambda o, v, s=None, **k: sent.append(v.reason) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    runner_mod.run(str(cfg), str(db), now=NOW)
    con = sqlite3.connect(db)
    got = [r[0] for r in con.execute("SELECT reason FROM alerts")]
    con.close()
    assert got == sent
    return sent


def test_the_runner_applies_the_ceiling_to_cache_prices(tmp_path, monkeypatch):
    ceiling = "  drop_max_ratio: 1.25\n"
    cases = {"a": (11945.0, "", ["big_drop"]),        # 沒設上限：春節高價照樣發（原本的行為）
             "b": (11945.0, ceiling, []),
             "c": (9000.0, ceiling, ["big_drop"])}    # 7,500 × 1.25 ＝ 9,375 以內
    for name, (price, extra, want) in cases.items():
        (tmp_path / name).mkdir()
        assert _run_cache(tmp_path / name, monkeypatch, price, extra) == want, name
