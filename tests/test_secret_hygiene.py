"""金鑰不會出現在錯誤訊息、完整錯誤追蹤、執行紀錄或寫出去的檔案裡（repo 和 Actions 紀錄都是公開的，2026-12-29）。
零真實 API，金鑰是假的。"""
from __future__ import annotations

import logging
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import (brightdata_flights, chocodata_flights, gflights2_flights, notify, quota,      # noqa: E402
                        scrapedo_flights, scrapingant_flights, serpapi_flights, travelpayouts,
                        zenrows_flights)

KEY = "FAKE1234567890abcdef1234567890"
TRIP = ("TPE", "NRT", "2027-01-05", "2027-01-10")


class _Wire:
    """假連線。down：斷線，例外原文帶著完整網址（真的 requests 就是這樣）；不然回一頁錯誤，把收到的東西原樣印回來。"""
    def __init__(self, down):
        self.down, self.headers = down, {}

    def request(self, method, url, params=None, headers=None, **k):
        url = requests.Request(method, url, params=params).prepare().url
        if self.down:
            raise requests.ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: {url}")
        text = f"error: you sent {url} with {headers}"
        return SimpleNamespace(status_code=500, text=text, headers={}, json=lambda: {"error": text})

    def get(self, url, **k):
        return self.request("GET", url, **k)

    def post(self, url, **k):
        return self.request("POST", url, **k)


CALLS = {
    "serpapi": ("SERPAPI_KEY", lambda s: serpapi_flights.search_google_flights(*TRIP, session=s)),
    "serpapi 額度": ("SERPAPI_KEY", lambda s: quota.fetch_quota(session=s)),
    "scrape.do": ("SCRAPEDO_KEY", lambda s: scrapedo_flights.search_flights(*TRIP, session=s)),
    "chocodata": ("CHOCODATA_API_KEY", lambda s: chocodata_flights.fetch(*TRIP, session=s)),
    "scrapingant": ("SCRAPINGANT_API_KEY", lambda s: scrapingant_flights.fetch(*TRIP, session=s)),
    "zenrows": ("ZENROWS_API_KEY", lambda s: zenrows_flights.fetch(*TRIP, session=s)),
    "brightdata": ("BRIGHTDATA_API_KEY", lambda s: brightdata_flights.fetch(*TRIP, session=s)),
    "google-flights2": ("RAPIDAPI_KEY", lambda s: gflights2_flights.fetch(*TRIP, session=s)),
    "travelpayouts": ("TRAVELPAYOUTS_TOKEN", lambda s: _travelpayouts(s)),
}


def _travelpayouts(session):
    return travelpayouts.TravelpayoutsClient(KEY, session).search_month("TPE", "NRT", "2027-01", max_retries=1)


@pytest.mark.parametrize("down", [True, False], ids=["斷線", "對方把收到的印回來"])
@pytest.mark.parametrize("name", CALLS)
def test_no_source_puts_its_key_in_an_error(monkeypatch, name, down):
    env, call = CALLS[name]
    monkeypatch.setenv(env, KEY)
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(Exception) as e:
        call(_Wire(down))
    assert not isinstance(e.value, (TypeError, AttributeError)), "假連線接錯了，這個測試沒有測到東西"
    assert KEY not in "".join(traceback.format_exception(e.value))


@pytest.mark.parametrize("name", ["serpapi", "scrape.do"])
def test_a_page_instead_of_json_does_not_leak_either(monkeypatch, name):
    """HTTP 200 但回的不是 JSON（擋機器人的頁面之類），內容把我們送的網址印出來。"""
    env, call = CALLS[name]
    monkeypatch.setenv(env, KEY)

    def not_json():
        raise ValueError("no json")
    wire = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=200, text=f"<html>?token={KEY}", json=not_json))
    with pytest.raises(RuntimeError) as e:
        call(wire)
    assert "non-JSON" in str(e.value) and KEY not in "".join(traceback.format_exception(e.value))


@pytest.mark.parametrize("down", [True, False], ids=["斷線", "對方把收到的印回來"])
def test_failed_notifications_do_not_log_the_token(monkeypatch, caplog, down):
    for name in ("TELEGRAM_BOT_TOKEN", "LINE_CHANNEL_ACCESS_TOKEN"):
        monkeypatch.setenv(name, KEY)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("LINE_USER_ID", "U1")
    with caplog.at_level(logging.DEBUG):
        assert not notify.send_telegram("x", _Wire(down)) and not notify.send_line("x", _Wire(down))
    assert "Telegram" in caplog.text and "LINE" in caplog.text and KEY not in caplog.text


def test_a_failed_quota_check_does_not_publish_the_key(tmp_path, caplog):
    """失敗訊息會寫進 docs/quota.json，隨 commit 公開，GitHub 只遮執行紀錄、不遮檔案。"""
    out = tmp_path / "quota.json"
    with caplog.at_level(logging.DEBUG):
        for down in (True, False):
            assert quota.snapshot(str(out), api_key=KEY, session=_Wire(down))["status"] == "error"
            assert KEY not in out.read_text(encoding="utf-8")
    assert KEY not in caplog.text
