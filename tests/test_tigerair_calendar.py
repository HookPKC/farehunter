"""虎航官網日曆（tigerair_calendar、tigerair_fares 表）的測試。零真實 API。挑線索與巡檢排序在 test_official_fares。

conftest 已經把 tigerair_calendar.fetch 換成一律失敗；這裡要測抓取結果時一律明確傳 fetcher。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import official_fares as of                         # noqa: E402
from farehunter import tigerair_calendar as tc                      # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 11, 21, 6, 17, tzinfo=timezone.utc)
AT = NOW.isoformat(timespec="seconds")
ROUTES = [("KHH", "OKA"), ("TPE", "NRT")]


def _d(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def _row(o, d, n, price, up="2026-11-21 13:00:00", cur="TWD"):
    return {"origin": o, "destination": d, "pricingCurrency": cur, "pricingDate": _d(n),
            "pricingAmount": f"{price:.3f}", "updatedAt": up}


def _store(tmp_path):
    return Store(str(tmp_path / "prices.db"))


def _page(price="9,000", airline="Tigerair Taiwan", nonstop=True):
    stop = "Nonstop flight" if nonstop else "1 stop flight"
    return (f'<html><li aria-label="From {price} New Taiwan dollars round trip total. {stop} '
            f'with {airline}. Leaves Kaohsiung at 6:50 AM."></li></html>')


# ---- 解析 --------------------------------------------------------------------------

def test_parse_keeps_our_directions_and_skips_malformed_rows():
    rows = [
        _row("KHH", "OKA", 10, 999),
        _row("OKA", "KHH", 15, 1299),                     # 回程方向也要
        _row("KHH", "BKK", 10, 1999),                     # 不是我們的線
        _row("KHH", "OKA", 11, 0),                        # 沒價
        _row("KHH", "OKA", 12, 999, cur="JPY"),           # 不是台幣
        {"origin": "KHH", "destination": "OKA", "pricingDate": "bad", "pricingAmount": "1"},
        {"origin": "KHH", "destination": "OKA", "pricingDate": _d(13)},           # 缺價格
        "not a dict",
    ]
    got = tc.parse(rows, {("KHH", "OKA"), ("OKA", "KHH")})
    assert got == {("KHH", "OKA", _d(10)): (999.0, "2026-11-21 13:00:00"),
                   ("OKA", "KHH", _d(15)): (1299.0, "2026-11-21 13:00:00")}


def test_parse_keeps_the_most_recently_updated_duplicate():
    rows = [_row("KHH", "OKA", 10, 1999, up="2026-11-20 08:00:00"),
            _row("KHH", "OKA", 10, 999, up="2026-11-21 08:00:00"),
            _row("KHH", "OKA", 10, 2999, up="2026-11-19 08:00:00")]
    assert tc.parse(rows, {("KHH", "OKA")}) == {("KHH", "OKA", _d(10)): (999.0, "2026-11-21 08:00:00")}


# ---- 收集：只記變化 ----------------------------------------------------------------

def _fetcher(by_station):
    return lambda station: by_station[station]


def test_collect_writes_only_new_or_changed_prices(tmp_path):
    st = _store(tmp_path)
    data = {"KHH": [_row("KHH", "OKA", 10, 999), _row("OKA", "KHH", 15, 1299)],
            "TPE": [_row("TPE", "NRT", 20, 2999)]}
    legs, stats = tc.collect(st, NOW, ROUTES, fetcher=_fetcher(data))
    assert legs == {("KHH", "OKA", _d(10)): 999.0, ("OKA", "KHH", _d(15)): 1299.0,
                    ("TPE", "NRT", _d(20)): 2999.0}
    assert stats == {"requests": 2, "ok": 2, "legs": 3, "written": 3, "errors": 0}

    later = NOW + timedelta(hours=1)
    _, again = tc.collect(st, later, ROUTES, fetcher=_fetcher(data))
    assert again["written"] == 0                                          # 沒變就不寫

    data["KHH"][0] = _row("KHH", "OKA", 10, 1999)                         # 特賣結束
    _, changed = tc.collect(st, later + timedelta(hours=1), ROUTES, fetcher=_fetcher(data))
    assert changed["written"] == 1
    hist = st.conn.execute("""SELECT price FROM tigerair_fares WHERE origin='KHH'
                              AND destination='OKA' ORDER BY fetched_at""").fetchall()
    assert [r[0] for r in hist] == [999.0, 1999.0]
    assert st.tigerair_latest()[("KHH", "OKA", _d(10))] == 1999.0


def test_one_station_failing_keeps_the_other_and_both_failing_writes_nothing(tmp_path):
    st = _store(tmp_path)

    def half(station):
        if station == "TPE":
            raise tc.TigerairError("HTTP 503")
        return [_row("KHH", "OKA", 10, 999)]

    legs, stats = tc.collect(st, NOW, ROUTES, fetcher=half)
    assert legs == {("KHH", "OKA", _d(10)): 999.0}
    assert (stats["ok"], stats["errors"], stats["written"]) == (1, 1, 1)

    def broken(station):
        raise ValueError("bug")

    legs, stats = tc.collect(st, NOW, ROUTES, fetcher=broken)
    assert legs == {} and (stats["errors"], stats["written"]) == (2, 0)


def test_old_departures_are_pruned(tmp_path):
    st = _store(tmp_path)
    st.conn.execute("INSERT INTO tigerair_fares VALUES ('KHH','OKA',?,999,NULL,?)",
                    (_d(-tc.KEEP_PAST_DAYS - 1), AT))
    st.conn.execute("INSERT INTO tigerair_fares VALUES ('KHH','OKA',?,999,NULL,?)",
                    (_d(-tc.KEEP_PAST_DAYS), AT))
    tc.collect(st, NOW, ROUTES, fetcher=lambda s: [_row("KHH", "OKA", 10, 999)])
    left = [r[0] for r in st.conn.execute("SELECT depart_date FROM tigerair_fares ORDER BY 1")]
    assert left == [_d(-tc.KEEP_PAST_DAYS), _d(10)]


def test_official_prices_never_reach_observations(tmp_path):
    """官網價是單程未稅，不是直飛來回實價：不進價格資料、看板、警報、統計。"""
    st = _store(tmp_path)
    tc.collect(st, NOW, ROUTES, fetcher=lambda s: [_row("KHH", "OKA", 10, 999),
                                                   _row("OKA", "KHH", 15, 999)])
    assert st.conn.execute("SELECT COUNT(*) FROM tigerair_fares").fetchone()[0] == 2
    assert st.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0
    assert st.conn.execute("SELECT COUNT(*) FROM observations_all").fetchone()[0] == 0


# ---- runner ------------------------------------------------------------------------

def _run(tmp_path, monkeypatch, tiger_fetch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
        "routes:\n  - origin: KHH\n    destination: OKA\n    absolute_threshold: 5000\n",
        encoding="utf-8")
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None,
                                       "search_month": lambda s, *a, **k: {}}))
    far = Offer("KHH", "OKA", _d(50), _d(55), 9999.0, "TWD", "IT", 0, "100")
    monkeypatch.setattr(runner_mod, "parse_offers", lambda *a, **k: [far])
    monkeypatch.setattr(runner_mod, "notify", lambda *a, **k: ["line"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    for name in ("CHOCODATA_API_KEY", "RAPIDAPI_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "k")
    asked = []
    monkeypatch.setattr(bd, "fetch", lambda o, d, dep, ret, **k: asked.append((dep, ret)) or _page())
    monkeypatch.setattr(tc, "fetch", tiger_fetch)
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    summary = runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=NOW)
    return summary, asked


def test_runner_collects_and_hands_the_cheapest_tigerair_days_to_the_sweep(tmp_path, monkeypatch):
    def fake(station):
        return [_row("KHH", "OKA", 20, 999), _row("OKA", "KHH", 25, 999),
                _row("KHH", "OKA", 21, 9999), _row("OKA", "KHH", 26, 9999)] if station == "KHH" else []

    summary, asked = _run(tmp_path, monkeypatch, fake)
    assert summary["tigerair"]["written"] == 4
    assert asked[0] == (_d(20), _d(25))                                  # 虎航線索最先查
    assert (_d(21), _d(26)) not in asked                                 # 19,998＋稅費超過上限，不挑
    st = Store(str(tmp_path / "prices.db"))
    assert st.conn.execute("SELECT COUNT(*) FROM observations WHERE price < 2000").fetchone()[0] == 0


def test_a_broken_tigerair_does_not_stop_the_run(tmp_path, monkeypatch):
    def boom(station):
        raise RuntimeError("bug")

    summary, asked = _run(tmp_path, monkeypatch, boom)
    assert summary["health"] is not None
    assert summary["tigerair"]["errors"] == 2
    assert asked                                                         # 巡檢照舊


# ---- 表不會一直長（2026-11-21：上線後每小時 240–270 筆變化）-------------------------

def test_only_dates_within_the_store_window_are_saved_but_hints_see_the_whole_year(tmp_path):
    st = _store(tmp_path)
    far = tc.STORE_DAYS_AHEAD + 30
    legs, stats = tc.collect(st, NOW, ROUTES, fetcher=lambda s: [
        _row("KHH", "OKA", 10, 999), _row("KHH", "OKA", far, 999), _row("OKA", "KHH", far + 5, 999)])
    assert ("KHH", "OKA", _d(far)) in legs and stats["legs"] == 3      # 線索照樣看得到遠期
    assert stats["written"] == 1
    saved = [r[0] for r in st.conn.execute("SELECT depart_date FROM tigerair_fares")]
    assert saved == [_d(10)]
    assert of.hints(legs, ROUTES, NOW, {}, limit=4) == {("KHH", "OKA"): [(_d(far), _d(far + 5))]}


def test_old_history_keeps_only_the_latest_row_per_day(tmp_path):
    st = _store(tmp_path)
    old = (NOW - timedelta(days=tc.HISTORY_DAYS + 1)).isoformat(timespec="seconds")
    older = (NOW - timedelta(days=tc.HISTORY_DAYS + 2)).isoformat(timespec="seconds")
    recent = (NOW - timedelta(days=1)).isoformat(timespec="seconds")
    st.conn.executemany("INSERT INTO tigerair_fares VALUES ('KHH','OKA',?,?,NULL,?)", [
        (_d(10), 1999.0, older), (_d(10), 999.0, old),                 # 舊的兩筆 → 只留 999
        (_d(20), 2999.0, old), (_d(20), 2499.0, recent)])              # 一舊一新 → 舊的刪、新的留
    st.conn.commit()
    tc.collect(st, NOW, ROUTES, fetcher=lambda s: [_row("KHH", "OKA", 10, 999),
                                                   _row("KHH", "OKA", 20, 2499)])
    rows = st.conn.execute("""SELECT depart_date, price FROM tigerair_fares
                              ORDER BY depart_date, rowid""").fetchall()
    assert [tuple(r) for r in rows] == [(_d(10), 999.0), (_d(20), 2499.0)]
    assert st.tigerair_latest() == {("KHH", "OKA", _d(10)): 999.0, ("KHH", "OKA", _d(20)): 2499.0}


def test_rows_saved_before_the_window_existed_are_dropped(tmp_path):
    st = _store(tmp_path)
    st.conn.execute("INSERT INTO tigerair_fares VALUES ('KHH','OKA',?,999,NULL,?)",
                    (_d(tc.STORE_DAYS_AHEAD + 1), AT))
    st.conn.commit()
    tc.collect(st, NOW, ROUTES, fetcher=lambda s: [_row("KHH", "OKA", 10, 999)])
    left = [r[0] for r in st.conn.execute("SELECT depart_date FROM tigerair_fares")]
    assert left == [_d(10)]
