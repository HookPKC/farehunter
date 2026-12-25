"""Google Flights 網址（google_links 與看板的 gfLink）的測試。零真實 API。

這裡只能鎖住「送出去的網址」；Google 收到後開出什麼，要在真實頁面和手機上看（PLAYBOOK 1-2）。
"""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from farehunter import brightdata_flights as bd                     # noqa: E402
from farehunter import google_links as gl                           # noqa: E402

TRIP = ("KHH", "NRT", "2027-03-01", "2027-03-06")
#: PyPI flights 0.11.1 對同一趟（去回都直飛、1 位成人、經濟艙）產生的 tfs
TFS = "CBwQAhogEgoyMDI3LTAzLTAxKABqBwgBEgNLSEhyBwgBEgNOUlQaIBIKMjAyNy0wMy0wNigAagcIARIDTlJUcgcIARIDS0hIQAFIAXABmAEB"


def test_people_get_nonstop_flights_both_ways_in_chinese_and_twd():
    """2026-12-25 在真實頁面上確認過：開出來帶「直達」篩選，KHH-KIX 02/01–02/04 顯示 14,485（舊連結是轉機回程的 12,102）。"""
    url = urlsplit(gl.booking_url(*TRIP))
    assert (url.scheme, url.netloc, url.path) == ("https", "www.google.com", "/travel/flights/search")
    assert parse_qs(url.query) == {"tfs": [TFS], "hl": ["zh-TW"], "curr": ["TWD"]}


def test_the_link_shows_what_the_sweep_looked_at():
    """人點進去的跟程式抓的是同一個查詢，價格才會一樣。"""
    fetched = parse_qs(urlsplit(bd.search_url(*TRIP)).query)
    assert fetched["tfs"] == parse_qs(urlsplit(gl.booking_url(*TRIP)).query)["tfs"]


def test_both_legs_carry_their_own_date_and_the_nonstop_limit():
    raw = base64.urlsafe_b64decode(TFS + "=" * (-len(TFS) % 4))
    assert gl.nonstop_tfs(*TRIP) == TFS
    out, back = raw.split(b"\x1a")[1:]
    assert b"2027-03-01\x28\x00" in out and out.index(b"KHH") < out.index(b"NRT")
    assert b"2027-03-06\x28\x00" in back and back.index(b"NRT") < back.index(b"KHH")


def test_a_trip_without_a_return_keeps_the_plain_search():
    for ret in (None, ""):
        assert gl.booking_url("KHH", "NRT", "2027-03-01", ret) == (
            "https://www.google.com/travel/flights?q=Flights%20from%20KHH%20to%20NRT%20on%202027-03-01")


@pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node")
def test_the_dashboard_builds_exactly_the_same_links():
    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    js = html[html.index("// ==== GFLINK-JS BEGIN"):html.index("// ==== GFLINK-JS END ====")]
    trips = [[o, d, a, b] for o in ("KHH", "TPE") for d in ("NRT", "KIX", "CTS", "FUK", "OKA", "NGO")
             for a, b in (("2027-01-09", "2027-01-11"), ("2027-12-30", "2028-01-03"), ("2027-06-30", None))]
    out = subprocess.run(["node", "-e", f"{js}\nconsole.log(JSON.stringify({json.dumps(trips)}.map(t => gfLink(...t))))"],
                         capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [gl.booking_url(*t) for t in trips]
