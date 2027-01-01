"""同期低價（seasonal）與大跌的價格上限（ADR 0006，2026-12-23）。零真實 API。"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import farehunter.runner as runner_mod                              # noqa: E402
from farehunter import seasonal                                     # noqa: E402
from farehunter.analyzer import evaluate                            # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.notify import format_alert                          # noqa: E402
from farehunter.other_dates import OtherDate                        # noqa: E402
from farehunter.storage import Store                                # noqa: E402

_TODAY = datetime.now(timezone.utc).date()
NOW = datetime(_TODAY.year, _TODAY.month, _TODAY.day, 4, 17, tzinfo=timezone.utc)
STAMP = NOW.isoformat(timespec="seconds")
RULE = {"quantile": 0.10, "below_median": 0.88, "max_ratio": 1.25, "window_days": 14,
        "lookback_days": 14, "min_samples": 10}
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


def _run(st, monkeypatch, cfg=CFG, now=NOW, legs=None):
    sent = []
    monkeypatch.setattr(runner_mod, "notify",
                        lambda o, v, s, **k: sent.append((o, v, s)) or ["telegram"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    runner_mod._sweep_alerts(st, cfg, now, line_budget=None, legs=legs)
    return sent


def _what(sent):
    return [(o.destination, o.depart_date, o.price, v.reason) for o, v, _ in sent]


# ---- 門檻計算 ------------------------------------------------------------------

def _limits(prices, base=8000, guess=(), **rule):
    """同期低價的標準 [(門檻, 平常價, 幾趟, 是不是官網)]。"""
    return [(t.limit, t.median, t.samples, t.official)
            for t in seasonal.thresholds(prices, base, seasonal.Rule(**rule), guess)]


def test_the_limit_is_the_strictest_of_the_three_conditions():
    assert _limits(SEASON) == [(9100, 11000, 12, False)]                              # 最便宜一成
    assert _limits(SEASON, 7000) == [(8750, 11000, 12, False)]                        # 固定門檻 × 1.25
    assert _limits([9900.0] + [11000.0] * 11) == [(9680, 11000, 12, False)]           # 中位數 × 0.88


def test_the_cheapest_tenth_of_a_bigger_season_is_not_just_the_minimum():
    prices = [8100.0, 8300.0, 8400.0] + [12000.0] * 27            # 30 趟：最便宜 3 趟
    assert _limits(prices, 7700) == [(8400, 12000, 30, False)]


def test_nothing_to_add_when_too_few_trips_or_the_fixed_threshold_already_covers_it():
    assert _limits(SEASON[:9]) == [] and _limits([]) == [] and len(_limits(SEASON[:10])) == 1
    assert _limits(SEASON, 9100) == []
    # 整段日期同一個價（TPE-NRT 8 月底整段 7,909）：最便宜一成就是平常價，不算好價
    assert _limits([7909.0] * 20, 7800) == []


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


def test_the_season_only_compares_trips_people_would_take(tmp_path):
    """同期行情跟通知用同一個晚數範圍：住 2 晚、8 晚的便宜票不能把「平常價」拉低。"""
    st = Store(str(tmp_path / "p.db"))
    for nights in (2, 3, 7, 8):
        _google(st, "KIX", _d(30 + nights), _d(30 + 2 * nights), 1000.0 * nights, at=_at(days=1))
    got = seasonal.recent(st, CFG["routes"][0], NOW, seasonal.Rule(**RULE), *seasonal.season(_d(35), seasonal.Rule()))
    assert sorted(p for _, p in got) == [3000.0, 7000.0]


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
    assert "觸發: 同期低價：8,944 TWD，比前後 14 天出發的平常價 11,000 便宜 19%（比過 12 組不同日期的 Google 實價）" in \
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


def test_the_same_wave_is_told_once_starting_with_the_cheapest(tmp_path, monkeypatch):
    """出發日差 14 天以內＝同一波：同一輪先說最便宜的，其他的不說；之後再便宜 5% 才再說。沒有「每天幾則」的限制。"""
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _season(st, SEASON, dest="NGO")
    _google(st, "KIX", _d(38), _d(43), 9000.0)                               # 日期在前、但沒那麼便宜
    _google(st, "KIX", _d(40), _d(47), 8700.0)
    _google(st, "NGO", _d(40), _d(47), 9000.0)                               # 別條線各算各的
    assert _what(_run(st, monkeypatch)) == [
        ("KIX", _d(40), 8700.0, "seasonal"), ("NGO", _d(40), 9000.0, "seasonal")]
    for hours, price, sent in ((1, 8270.0, False), (2, 8260.0, True)):       # 8,700 × 0.95 ＝ 8,265
        later = NOW + timedelta(hours=hours)
        _google(st, "KIX", _d(36), _d(41), price, at=later.isoformat(timespec="seconds"))
        assert _what(_run(st, monkeypatch, now=later)) == ([("KIX", _d(36), price, "seasonal")] if sent else [])


def test_fixed_threshold_alerts_are_part_of_the_wave_too(tmp_path, monkeypatch):
    """2026-12-30 桃園飛東京一天 13 則，都低於固定門檻、每個出發日一則。"""
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    for i, price in enumerate((7900.0, 7800.0, 7700.0)):
        _google(st, "KIX", _d(38 + i), _d(43 + i), price)
    _google(st, "KIX", _d(42), _d(48), 9000.0)
    assert _what(_run(st, monkeypatch)) == [("KIX", _d(40), 7700.0, "absolute")]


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


def _run_cache(tmp_path, monkeypatch, price, extra="", told=()):
    """整條主流程：快取裡 _d(40) 出發平常 20,000（該日 25 筆），這輪看到 price。沒有 Google 金鑰。
    told：剛剛用「已驗證」通知過的 (第幾天出發, 價格)。"""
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
    for dep, was in told:
        st.record_alert("KHH", "NRT", _d(dep), was, "seasonal", return_date=_d(dep + 5), carrier_signature="IT",
                        price_source="google", price_status="verified")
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
    got = [r[0] for r in con.execute("SELECT reason FROM alerts")][len(told):]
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


def test_cache_prices_do_not_repeat_a_wave_already_told(tmp_path, monkeypatch):
    for name, told, want in (("same", (30, 9000.0), []), ("cheaper", (30, 9500.0), ["big_drop"]),
                             ("far", (55, 9000.0), ["big_drop"])):
        (tmp_path / name).mkdir()
        assert _run_cache(tmp_path / name, monkeypatch, 9000.0, told=[told]) == want, name


# ---- 官網每天的票價當平常價：2026-12-27 樣本不足時用，2027-01-01 起兩邊都看 -------------------------

def _legs(cheap=None, *, dest="KIX", days=range(15, 56), one_way=6000.0):
    """官網估價：days 每天都有票，去回各 one_way（來回 12,000）；cheap＝{第幾天: 去程價}。"""
    legs = {("KHH", dest, _d(n)): one_way for n in days}
    legs.update({(dest, "KHH", _d(n)): one_way for n in range(min(days), max(days) + 11)})
    legs.update({("KHH", dest, _d(n)): p for n, p in (cheap or {}).items()})
    return legs


def test_official_fares_fill_in_when_google_checked_too_few_trips(tmp_path, monkeypatch):
    """四月出發的日子 Google 只查過幾趟，湊不滿 10 趟；官網每天都有票價，看得出 8,900 比平常便宜很多。"""
    for price, legs, sent in ((8900, _legs(), 1), (8900, None, 0), (9100, _legs(), 0)):
        st = Store(str(tmp_path / f"{price}{bool(legs)}.db"))
        _season(st, [11000.0] * 9)
        _google(st, "KIX", _d(36), _d(41), price)
        got = _run(st, monkeypatch, legs=legs)
        assert len(got) == sent, (price, bool(legs))           # 9,000＝官網中位數 12,000 的 75%
    st = Store(str(tmp_path / "text.db"))
    _google(st, "KIX", _d(36), _d(41), 8900)
    (offer, verdict, state), = _run(st, monkeypatch, legs=_legs())
    assert verdict.reason == seasonal.REASON and state.state == "verified"
    assert verdict.detail == ("同期低價：8,900 TWD，比前後 14 天出發的平常價約 12,000 便宜 26%"
                              "（比過 145 組不同日期的官網估價）")


@pytest.mark.parametrize("price, usual", [
    (9100, "平常價 11,000 便宜 17%（比過 12 組不同日期的 Google 實價）"),       # 兩邊都便宜：寫 Google 的，比較準
    (9101, "平常價約 13,000 便宜 30%（比過 145 組不同日期的官網估價）"),        # 只有官網看得出便宜
    (9750, "平常價約 13,000 便宜 25%（比過 145 組不同日期的官網估價）"),
    (9751, None),
])
def test_cheap_by_either_yardstick_is_enough(tmp_path, monkeypatch, price, usual):
    """巡檢專挑便宜的日子查，Google 的「平常價」會越來越低；官網每天都有票價，不受影響。低於其中一邊的標準就通知。"""
    st = Store(str(tmp_path / "p.db"))
    _season(st, SEASON)
    _google(st, "KIX", _d(36), _d(41), float(price))
    sent = _run(st, monkeypatch, legs=_legs(one_way=6500.0))
    assert [v.detail.split("出發的")[1] for _, v, _ in sent] == ([usual] if usual else [])


def test_the_official_yardstick_is_stricter_in_all_four_ways():
    def limit(guess, base=8000, prices=()):
        got = [x for x in _limits(list(prices), base, guess) if x[3]]
        assert all(x[2] == len(guess) for x in got)
        return got[0][0] if got else None

    usual = [12000.0] * 200
    assert limit(usual) == 9000                                 # 低 25% 才算（Google 那邊是 12%）
    assert limit([8200.0] * 5 + [8600.0] * 10 + usual) == 8600  # 還要在最便宜的 5% 以內（215 種裡的第 10 名）
    assert limit([20000.0] * 200) == limit([20000.0] * 200, prices=[15000.0] * 3) == 10000     # 也不超過固定門檻的 1.25 倍
    assert limit(usual, base=9500) is None                      # 不比固定門檻高就不用
    assert limit([12000.0] * 14) is None and limit([12000.0] * 15) == 9000    # 至少 15 種組合
    # Google 查過的同期票裡也要排在最便宜的四分之一：官網看起來便宜，但好幾趟都更便宜的不算（2026-12-28 高雄飛大阪
    # 8,906，同期查過的 5 趟有 3 趟更便宜）
    assert limit(usual, prices=[8100.0, 8200.0, 8300.0] + [9500.0] * 9) == 8300                # 12 趟裡的第 3 便宜
    assert limit(usual, prices=[8100.0, 9500.0, 9500.0]) == 8100                                # 查過的很少：不能比它們貴
    assert limit(usual, prices=[7900.0, 9500.0]) is None                                        # 固定門檻以下的已經另外通知


def test_the_official_season_covers_the_same_trips_as_the_google_one():
    """同期＝出發日前後 14 天、住 3–7 晚；兩天內出發的不算。"""
    route, rule = CFG["routes"][0], seasonal.Rule(**RULE)
    legs = _legs({21: 100.0, 22: 200.0, 50: 300.0, 51: 400.0}, days=range(0, 70))
    got = seasonal.official_season(legs, route, _d(36), NOW, rule)
    assert len(got) == 29 * 5 and 6200.0 in got and 6300.0 in got and 6100.0 not in got and 6400.0 not in got
    near = seasonal.official_season(_legs({1: 100.0, 2: 200.0}, days=range(0, 30)), route, _d(5), NOW, rule)
    assert 6200.0 in near and 6100.0 not in near and len(near) == (19 - 2 + 1) * 5
    returns = {("KHH", "KIX", _d(30)): 1000.0, **{("KIX", "KHH", _d(30 + n)): 100.0 * n for n in (2, 3, 7, 8)}}
    assert seasonal.official_season(returns, route, _d(36), NOW, rule) == [1300.0, 1700.0]          # 3 和 7 晚
    assert seasonal.official_season({}, route, _d(36), NOW, rule) == []
    only_out = {k: v for k, v in legs.items() if k[0] == "KHH"}
    assert seasonal.official_season(only_out, route, _d(36), NOW, rule) == []


def test_a_whole_run_judges_with_this_hours_official_fares(tmp_path, monkeypatch):
    """整輪跑一次：本輪抓的官網票價同時交給警報和巡檢排程。"""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n  seasonal: true\n"
                   "routes:\n  - {origin: KHH, destination: CTS, absolute_threshold: 12000, sweep_alerts: true}\n",
                   encoding="utf-8")
    legs = _legs({16: 5000.0}, dest="CTS", one_way=10000.0)                                # 第 16 天去程特價
    fares = {k: p - 1250 for k, p in legs.items()}                                        # 官網是未稅價
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None, "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers",
                        lambda *a, **k: [Offer("KHH", "CTS", _d(50), _d(55), 29999.0, "TWD", "IT", 0, "100")])
    monkeypatch.setattr(runner_mod.tigerair_calendar, "collect", lambda *a: (fares, {}))
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    sent, near = [], []
    monkeypatch.setattr(runner_mod, "notify",
                        lambda o, v, s, **k: sent.append((o.price, v.detail, k["others"])) or ["telegram"])

    def sweep(self, *a):
        near.append(self.plan.limits.ratio("KHH", "CTS", _d(36), 15000))
        _google(self.store, "CTS", _d(36), _d(41), 14900)

    monkeypatch.setattr(runner_mod.brightdata, "configured", lambda: True)
    monkeypatch.setattr(runner_mod.brightdata.Verifier, "_allowance", lambda s: 0)
    monkeypatch.setattr(runner_mod.brightdata.Verifier, "sweep", sweep)
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW)
    assert [x[0] for x in sent] == [14900] and "平常價約 20,000 便宜 26%" in sent[0][1]
    assert sent[0][2] == [OtherDate(_d(16), _d(21), 15000.0, True)]        # 通知附的其他日期也用這輪的票價
    assert near == [1.0]                                       # 巡檢的「接近門檻」用同一條線（15,000）

