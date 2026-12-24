"""google-flights2 第二驗證來源（ADR 0005）的測試。零真實 API：一律注入假的 fetch／session。"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import gflights2_flights as g2                      # noqa: E402
import farehunter.runner as runner_mod                              # noqa: E402
from farehunter.models import Offer                                 # noqa: E402
from farehunter.storage import Store                                # noqa: E402

NOW = datetime(2026, 11, 15, 6, 17, tzinfo=timezone.utc)
DEP = (NOW.date() + timedelta(days=40)).isoformat()
RET = (NOW.date() + timedelta(days=45)).isoformat()
KEY = "rapid-key-123"


def _it(price, *legs):
    """legs：(航空公司名稱, 班號)。回應裡 stops 一律是 0（實測：連轉機也是 0）。
    next_token 用「token-班號」，查回程清單時看得出選的是哪個去程。"""
    return {"price": price, "stops": 0, "next_token": f"token-{legs[0][1]}",
            "flights": [{"airline": a, "flight_number": n} for a, n in legs]}


def _body(top=(), other=()):
    return {"status": True, "message": "Success",
            "data": {"itineraries": {"topFlights": list(top), "otherFlights": list(other)},
                     "priceHistory": {"summary": {"current": 1}}}}


# 2026-11-14 實測 KHH-NRT 11/30–12/07 的形狀
REAL = _body(top=[_it(11114, ("Jetstar", "GK 18")), _it(13087, ("Thai AirAsia", "FD 234")),
                  _it(14468, ("China Airlines", "CI 126"))],
             other=[_it(9000, ("Hong Kong Express", "UO 131"), ("Hong Kong Express", "UO 650")),
                    _it("unavailable", ("Vietnam Airlines", "VN 587"), ("Vietnam Airlines", "VN 310")),
                    _it(13100, ("United", "UA 838"))])


def _returns(**totals):
    """回程清單的替身：去程班號（空格換成 _）→ 直飛回程的來回總價；沒列的去程只有轉機回程。記下查了哪些。"""
    asked = []

    def f(token, session=None):
        asked.append(token)
        total = totals.get(token.removeprefix("token-").replace(" ", "_"))
        rows = [_it(5000, ("Peach", "MM 1"), ("Peach", "MM 2"))]           # 轉機回程比較便宜，不能用
        if total:
            rows += [_it(total + 700, ("Jetstar", "GK 19")), _it(total, ("Jetstar", "GK 17"))]
        return _body(other=rows)
    return f, asked


def test_parse_ignores_the_stops_field_and_unavailable_prices():
    its = g2.parse(REAL)
    assert [(i.price, i.nonstop, i.carriers) for i in its] == [
        (11114.0, True, "GK"), (13087.0, True, "FD"), (14468.0, True, "CI"),
        (9000.0, False, "UO"), (13100.0, True, "UA")]


def test_parse_of_garbage_is_empty():
    assert g2.parse({}) == [] and g2.parse({"data": None}) == [] and g2.parse("x") == []


def test_an_unreadable_flight_number_gives_no_carrier():
    it, = g2.parse(_body(top=[_it(8000, ("Mystery Air", ""))]))
    assert it.carriers is None


class _Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class _Session:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return self.resp


def test_fetch_sends_the_key_in_a_header_not_the_url(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_KEY", KEY)
    s = _Session(_Resp(200, REAL))
    assert g2.fetch("KHH", "NRT", DEP, RET, session=s) is REAL
    url, kw = s.calls[0]
    assert KEY not in url and KEY not in str(kw["params"])
    assert kw["headers"]["X-RapidAPI-Key"] == KEY
    assert kw["params"]["departure_id"] == "KHH" and kw["params"]["return_date"] == RET
    assert kw["params"]["currency"] == "TWD"


def test_fetch_errors_never_carry_the_key(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_KEY", KEY)
    with pytest.raises(g2.GFlights2Timeout) as e:
        g2.fetch("KHH", "NRT", DEP, RET, session=_Session(exc=requests.ReadTimeout(f"key={KEY}")))
    assert str(e.value) == "transport: ReadTimeout" and e.value.__cause__ is None
    with pytest.raises(g2.GFlights2Error) as e:
        g2.fetch("KHH", "NRT", DEP, RET, session=_Session(_Resp(429, None, f"quota for {KEY}")))
    assert "429" in str(e.value) and KEY not in str(e.value)
    with pytest.raises(g2.GFlights2Error):
        g2.fetch("KHH", "NRT", DEP, RET, session=_Session(_Resp(200, {
            "status": False, "message": [{"departure_id": "Departure ID is required."}]})))


def test_fetch_returns_sends_only_the_token_of_the_chosen_flight(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_KEY", KEY)
    s = _Session(_Resp(200, REAL))
    assert g2.fetch_returns("token-GK 18", session=s) is REAL
    (url, kw), = s.calls
    assert url == g2.RETURNS_URL and kw["headers"]["X-RapidAPI-Key"] == KEY
    assert kw["params"]["next_token"] == "token-GK 18" and kw["params"]["currency"] == "TWD"


def test_allowance_is_capped_per_run_per_day_and_per_30_days(tmp_path):
    """上限算的是請求次數，left 算的是還能驗證幾則：一則最多 2 次請求（搜尋＋回程清單）。"""
    st = Store(str(tmp_path / "prices.db"))
    assert g2.Verifier(st, NOW).left == g2.PER_RUN_MAX
    for _ in range(g2.DAILY_MAX - 3):
        st.record_api_usage(g2.PROVIDER, NOW.date().isoformat(), ok=True)
    assert g2.Verifier(st, NOW).left == 1                               # 剩 3 次請求：只夠 1 則
    for _ in range(2):
        st.record_api_usage(g2.PROVIDER, NOW.date().isoformat(), ok=True)
    assert g2.Verifier(st, NOW).left == 0                               # 剩 1 次：不夠查完一則
    assert g2.Verifier(st, NOW + timedelta(days=1)).left == g2.PER_RUN_MAX
    for _ in range(g2.WINDOW_MAX):
        st.record_api_usage(g2.PROVIDER, (NOW.date() - timedelta(days=10)).isoformat(), ok=True)
    assert g2.Verifier(st, NOW + timedelta(days=1)).left == 0          # 近 30 天用滿
    assert g2.Verifier(st, NOW + timedelta(days=25)).left == g2.PER_RUN_MAX   # 滾出視窗
    for _ in range(50):                                                 # Bright Data 的用量不算
        st.record_api_usage(bd.PROVIDER, (NOW + timedelta(days=25)).date().isoformat(), ok=True)
    assert g2.Verifier(st, NOW + timedelta(days=25)).left == g2.PER_RUN_MAX


def test_an_empty_result_is_not_retried(tmp_path):
    """JSON API 的空結果就是沒有：不像 Bright Data 那樣同一輪重查，免得白花每月 150 次的額度。"""
    st = Store(str(tmp_path / "prices.db"))
    calls = []
    v = g2.Verifier(st, NOW, fetcher=lambda *a: calls.append(a) or _body())
    assert v.verify_alert("KHH", "NRT", DEP, RET, "FD") is None
    assert len(calls) == 1 and v.stats["alert_retries"] == 0 and v.stats["errors"] == 1


def test_check_records_the_price_with_a_nonstop_return(tmp_path, monkeypatch):
    """搜尋結果的價格（泰亞航 13,087）可能配轉機回程：再查一次回程清單，寫入直飛回程的 13,900。
    其他去程沒查過回程，不知道去回都直飛要多少錢，不寫入。"""
    f, asked = _returns(FD_234=13900)
    monkeypatch.setattr(g2, "fetch_returns", f)
    st = Store(str(tmp_path / "prices.db"))
    v = g2.Verifier(st, NOW, fetcher=lambda *a: REAL)
    auth = v.check("KHH", "NRT", DEP, RET, "FD")
    assert (auth.price, auth.carriers, auth.provider, auth.source) == (13900.0, "FD", "gflights2", "google")
    rows = st.conn.execute("SELECT price, carriers, fare_class, provider FROM observations").fetchall()
    assert [tuple(r) for r in rows] == [(13900.0, "FD", "any", "gflights2")]
    assert asked == ["token-FD 234"] and v.stats["requests"] == 2 and v.left == g2.PER_RUN_MAX - 1
    assert st.api_usage_since("gflights2", "2026-11-01") == 2           # 兩次請求都記帳
    assert st.api_usage_since("brightdata", "2026-11-01") == 0
    assert v.checked_recently("KHH", "NRT", DEP, RET, "FD")
    assert not bd.Verifier(st, NOW, allowance=0).checked_recently("KHH", "NRT", DEP, RET, "FD")


def test_the_cheapest_flight_of_the_wanted_airline_is_the_one_looked_up(tmp_path, monkeypatch):
    body = _body(top=[_it(9900, ("Jetstar", "GK 14")), _it(8800, ("Jetstar", "GK 18")),
                      _it(7000, ("Peach", "MM 28")), _it(6000, ("Jetstar", "GK 2"), ("Jetstar", "GK 4"))])
    f, asked = _returns(GK_18=9100, GK_14=10100, MM_28=7000)
    monkeypatch.setattr(g2, "fetch_returns", f)
    v = g2.Verifier(Store(str(tmp_path / "prices.db")), NOW, fetcher=lambda *a: body)
    assert v.check("KHH", "NRT", DEP, RET, "GK").price == 9100.0 and asked == ["token-GK 18"]


def test_only_connecting_returns_means_no_nonstop_price(tmp_path, monkeypatch):
    f, asked = _returns()                                       # 回程清單裡只有轉機
    monkeypatch.setattr(g2, "fetch_returns", f)
    st = Store(str(tmp_path / "prices.db"))
    v = g2.Verifier(st, NOW, fetcher=lambda *a: REAL)
    assert v.check("KHH", "NRT", DEP, RET, "GK") is None and asked == ["token-GK 18"]
    assert (v.stats["ok"], v.stats["no_direct"], v.stats["errors"]) == (1, 1, 0)
    assert st.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0
    assert v.checked_recently("KHH", "NRT", DEP, RET, "GK")


def test_an_absent_airline_costs_one_request(tmp_path, monkeypatch):
    f, asked = _returns(GK_18=9100)
    monkeypatch.setattr(g2, "fetch_returns", f)
    st = Store(str(tmp_path / "prices.db"))
    v = g2.Verifier(st, NOW, fetcher=lambda *a: REAL)
    assert v.check("KHH", "NRT", DEP, RET, "IT") is None and asked == []
    assert st.api_usage_since("gflights2", "2026-11-01") == 1 and v.stats["no_direct"] == 1


def test_a_failed_return_lookup_is_counted_and_leaves_no_price(tmp_path, monkeypatch):
    def boom(token, session=None):
        raise g2.GFlights2Error("HTTP 429: quota")
    monkeypatch.setattr(g2, "fetch_returns", boom)
    st = Store(str(tmp_path / "prices.db"))
    v = g2.Verifier(st, NOW, fetcher=lambda *a: REAL)
    assert v.check("KHH", "NRT", DEP, RET, "GK") is None
    assert v.stats["errors"] == 1 and st.api_usage_since("gflights2", "2026-11-01") == 2
    assert st.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0


# ---- runner：Bright Data 驗證不到時才問第二來源 ------------------------------------

def _label(price, airline):
    return (f'<li aria-label="From {price} New Taiwan dollars round trip total. Nonstop flight '
            f'with {airline}. Leaves Kaohsiung at 6:50 AM."></li>')


def _run(tmp_path, monkeypatch, *, bd_fetch=None, g2_fetch=None, offers=None, now=NOW,
         picker=None, returns=None):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "defaults:\n  currency: twd\n  months_ahead: 1\n  pause_seconds: 0\n"
        "routes:\n  - origin: KHH\n    destination: NRT\n    absolute_threshold: 8000\n",
        encoding="utf-8")
    offers = offers or [Offer("KHH", "NRT", DEP, RET, 7761.0, "TWD", "GK", 0, "180")]
    monkeypatch.setattr(runner_mod, "TravelpayoutsClient",
                        type("C", (), {"__init__": lambda s, *a, **k: None,
                                       "search_month": lambda s, *a, **k: {}}))
    monkeypatch.setattr(runner_mod, "parse_offers", lambda *a, **k: list(offers))
    sent = []
    monkeypatch.setattr(runner_mod, "notify",
                        lambda o, v, st=None, **k: sent.append((o.price, st.state)) or ["line"])
    monkeypatch.setattr(runner_mod, "channels_configured", lambda: True)
    monkeypatch.delenv("CHOCODATA_API_KEY", raising=False)
    for name, mod, f in (("BRIGHTDATA_API_KEY", bd, bd_fetch), ("RAPIDAPI_KEY", g2, g2_fetch)):
        if f is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, "k")
            monkeypatch.setattr(mod, "fetch", f)
    monkeypatch.setattr(bd.Verifier, "sweep", lambda self, c, r: None)
    monkeypatch.setattr(g2, "fetch_picker", picker or (lambda *a, **k: []))   # 測試絕不連外
    monkeypatch.setattr(g2, "fetch_returns", _returns(**(returns or {}))[0])
    monkeypatch.setenv("FAREHUNTER_FORCE", "1")
    summary = runner_mod.run(str(cfg), str(tmp_path / "prices.db"), now=now)
    return summary, sent


def _counting(result):
    calls = []

    def f(*a):
        calls.append(a)
        if isinstance(result, Exception):
            raise result
        return result
    return f, calls


def test_without_a_key_the_runner_never_calls_it(tmp_path, monkeypatch):
    summary, sent = _run(tmp_path, monkeypatch)
    assert "gflights2" not in summary and sent == [(7761.0, "unverified")]


def test_it_is_not_asked_when_bright_data_already_verified(tmp_path, monkeypatch):
    g, calls = _counting(REAL)
    summary, sent = _run(tmp_path, monkeypatch, g2_fetch=g,
                         bd_fetch=lambda *a: "<html>" + _label("7,650", "Jetstar") + "</html>")
    assert calls == [] and sent == [(7650.0, "verified")]
    assert summary["gflights2"]["requests"] == 0


def test_it_verifies_what_bright_data_could_not(tmp_path, monkeypatch):
    """Bright Data 的頁面上沒有捷星 → 原本會以未驗證發出；第二來源查到捷星 7,700 → 已驗證。"""
    g, calls = _counting(_body(top=[_it(7600, ("Jetstar", "GK 18"))]))
    summary, sent = _run(tmp_path, monkeypatch, g2_fetch=g, returns={"GK_18": 7700},
                         bd_fetch=lambda *a: "<html>" + _label("9,500", "Tigerair Taiwan") + "</html>")
    assert len(calls) == 1 and sent == [(7700.0, "verified")]
    assert summary["gflights2"]["alerts_checked"] == 1


def test_it_stops_an_alert_that_is_only_cheap_with_a_connecting_return(tmp_path, monkeypatch):
    """搜尋結果顯示捷星 7,700（低於門檻），但直飛回程要 11,114：不便宜，不發。"""
    g, calls = _counting(_body(top=[_it(7700, ("Jetstar", "GK 18"))]))
    b, _ = _counting(bd.BrightDataTimeout("transport: ReadTimeout"))
    summary, sent = _run(tmp_path, monkeypatch, g2_fetch=g, bd_fetch=b, returns={"GK_18": 11114})
    assert len(calls) == 1 and sent == []
    con = sqlite3.connect(tmp_path / "prices.db")
    assert con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0
    con.close()


def test_it_works_alone_and_is_not_asked_again_within_a_day(tmp_path, monkeypatch):
    g, calls = _counting(_body(top=[_it(9000, ("Tigerair Taiwan", "IT 280"))]))   # 沒有捷星
    summary, sent = _run(tmp_path, monkeypatch, g2_fetch=g)
    assert len(calls) == 1 and sent == [(7761.0, "unverified")]
    _run(tmp_path, monkeypatch, g2_fetch=g, now=NOW + timedelta(hours=1))
    assert len(calls) == 1


def test_a_failing_second_source_leaves_the_alert_as_it_was(tmp_path, monkeypatch):
    g, calls = _counting(g2.GFlights2Error("HTTP 429: quota"))
    summary, sent = _run(tmp_path, monkeypatch, g2_fetch=g)
    assert sent == [(7761.0, "unverified")] and summary["gflights2"]["errors"] == 1
