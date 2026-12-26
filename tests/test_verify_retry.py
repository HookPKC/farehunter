"""便宜日驗證：Scrape.do 暫時失敗時重試、一直失敗才讓 workflow 變紅、失敗也不擋後面的步驟。零真實 API。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from farehunter import scrapedo_flights as sd                       # noqa: E402
from farehunter import verify_airlines as va                        # noqa: E402

DOWN = "HTTP 502: Please try again, and if the issue continues, contact support."
TOKYO = {"origin": "TPE", "destination": "NRT", "depart_date": "2099-01-27", "return_date": "2099-02-02",
         "price": 12071, "kind": "cheap_day", "discount_pct": 18}
OSAKA = {**TOKYO, "origin": "KHH", "destination": "KIX", "price": 9000}
DAY = datetime(2099, 1, 5, 14, 30, tzinfo=timezone.utc)
PAGE = {"best_flights": [{"flights": [{"flight_number": "GK 12"}], "price": 12500}]}


class Scrape:
    """假的 Scrape.do：照順序回每一次的結果（例外就丟出來），記下查了哪些、等了多久。"""

    def __init__(self, monkeypatch, *replies, seconds=57.0):
        self.asked, self.slept, self.clock, self.replies = [], [], 0.0, list(replies)
        self.seconds = seconds
        monkeypatch.setattr(va, "search_flights", self.search)
        monkeypatch.setattr(va.time, "sleep", self.slept.append)
        monkeypatch.setattr(va.time, "monotonic", lambda: self.clock)

    def search(self, o, d, dep, ret):
        self.asked.append(f"{o}-{d}")
        self.clock += self.seconds
        reply = self.replies.pop(0) if self.replies else sd.ScrapeDoUnavailable(DOWN)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def verify(tmp_path, monkeypatch):
    def run(*candidates, day=0):
        monkeypatch.setattr(va, "pick_candidates", lambda store, data_path=None: list(candidates))
        return va.run(str(tmp_path / "t.db"), report_path=str(tmp_path / "report.json"),
                      now=DAY + timedelta(days=day))
    run.report = lambda: json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    return run


def test_a_temporary_failure_is_tried_again(verify, monkeypatch):
    s = Scrape(monkeypatch, sd.ScrapeDoUnavailable(DOWN), PAGE)
    out = verify(TOKYO)
    assert (out["searched"], out["verified"], out["errors"], out["retries"]) == (1, 1, 0, 1)
    assert s.asked == ["TPE-NRT", "TPE-NRT"] and va.RETRY_PAUSE_S in s.slept
    assert verify.report()["errors"] == [] and va.exit_code(out) == 0


def test_the_other_trips_go_first_before_a_retry(verify, monkeypatch):
    s = Scrape(monkeypatch, sd.ScrapeDoUnavailable(DOWN), PAGE, PAGE)
    out = verify(TOKYO, OSAKA)
    assert s.asked == ["TPE-NRT", "KHH-KIX", "TPE-NRT"] and out["verified"] == 2


def test_it_gives_up_after_three_tries_or_when_time_is_short(verify, monkeypatch):
    s = Scrape(monkeypatch)
    out = verify(TOKYO)
    assert len(s.asked) == va.ATTEMPTS == 3 and (out["errors"], out["verified"]) == (1, 0)
    assert len(verify.report()["errors"]) == 1                       # 一趟只記一次，不是每試一次記一筆
    slow = Scrape(monkeypatch, seconds=va.RETRY_DEADLINE_S * 0.4)
    out = verify(TOKYO, OSAKA)
    assert slow.asked == ["TPE-NRT", "KHH-KIX", "TPE-NRT"]           # 第一趟還來得及重試，之後就不再試
    assert (out["errors"], out["retries"]) == (2, 1) and len(verify.report()["errors"]) == 2


def test_worst_case_still_fits_in_the_job(verify, monkeypatch):
    """三趟都一直逾時（一次 90 秒）：驗證要在 job 的 15 分鐘內結束，留時間給後面的步驟。"""
    s = Scrape(monkeypatch, seconds=90)
    verify(TOKYO, OSAKA, {**TOKYO, "origin": "KHH"})
    limit = yaml.safe_load((ROOT / ".github/workflows/verify-airlines.yml").read_text(encoding="utf-8"))
    assert s.clock + sum(s.slept) < limit["jobs"]["verify"]["timeout-minutes"] * 60 - 180


def test_an_error_that_retrying_cannot_fix_is_not_retried(verify, monkeypatch):
    s = Scrape(monkeypatch, sd.ScrapeDoError("HTTP 401: no credits left"))
    out = verify(TOKYO)
    assert len(s.asked) == 1 and out["errors"] == 1 and out["retries"] == 0


def test_only_three_bad_days_in_a_row_turn_the_workflow_red(verify, monkeypatch):
    Scrape(monkeypatch)
    codes = [va.exit_code(verify(TOKYO, day=n)) for n in range(4)]
    assert codes == [0, 0, 1, 1]
    assert verify.report()["failed_days"] == ["2099-01-05", "2099-01-06", "2099-01-07", "2099-01-08"]


def test_running_it_by_hand_again_on_the_same_day_counts_once(verify, monkeypatch):
    Scrape(monkeypatch)
    assert [va.exit_code(verify(TOKYO)) for _ in range(4)] == [0, 0, 0, 0]
    assert verify.report()["failed_days"] == ["2099-01-05"]


def test_a_good_day_or_a_partly_good_day_starts_the_count_again(verify, monkeypatch):
    Scrape(monkeypatch)
    verify(TOKYO), verify(TOKYO, day=1)
    Scrape(monkeypatch, PAGE, *[sd.ScrapeDoUnavailable(DOWN)] * 3)
    out = verify(TOKYO, OSAKA, day=2)
    assert (out["verified"], out["errors"], out["failed_days"]) == (1, 1, [])
    Scrape(monkeypatch)
    assert va.exit_code(verify(TOKYO, day=3)) == 0


def test_a_day_with_nothing_to_check_neither_counts_nor_resets(verify, monkeypatch):
    Scrape(monkeypatch)
    verify(TOKYO), verify(TOKYO, day=1)
    quiet = verify(day=2)
    assert len(quiet["failed_days"]) == 2 and va.exit_code(quiet) == 0
    assert va.exit_code(verify(TOKYO, day=3)) == 1
    assert va.exit_code(verify(day=4)) == 0                          # 沒查就不會再紅一次


def test_a_broken_or_old_report_file_counts_from_zero(verify, tmp_path, monkeypatch):
    for text in ("", "[]", '{"summary": {}}', '{"failed_days": null}', '{"failed_days": 5}'):
        (tmp_path / "report.json").write_text(text, encoding="utf-8")
        Scrape(monkeypatch)
        assert verify(TOKYO)["failed_days"] == ["2099-01-05"], text


# ---- 哪些錯誤值得再試 ------------------------------------------------------------------

class _Reply:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError
        return self._body


@pytest.mark.parametrize("reply, again", [
    (_Reply(502, {"message": "Please try again"}), True), (_Reply(503, "<html>"), True),
    (requests.ReadTimeout("token=k-secret"), True), (requests.ConnectionError("token=k-secret"), True),
    (_Reply(401, {"message": "no credits"}), False), (_Reply(400, "bad"), False),
    (_Reply(200, {"error": "bad date"}), False)])
def test_which_errors_are_worth_another_try(reply, again):
    class Session:
        def get(self, *a, **k):
            if isinstance(reply, Exception):
                raise reply
            return reply

    with pytest.raises(sd.ScrapeDoError) as e:
        sd.search_flights("TPE", "NRT", "2099-01-27", "2099-02-02", api_key="k-secret", session=Session())
    assert isinstance(e.value, sd.ScrapeDoUnavailable) is again and "k-secret" not in str(e.value)


# ---- workflow：失敗不擋後面的步驟，最後才變紅 -------------------------------------------------

def test_a_failed_check_does_not_skip_the_dashboard_push_or_commit():
    wf = yaml.safe_load((ROOT / ".github/workflows/verify-airlines.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["verify"]["steps"]
    names = [s.get("name") for s in steps]
    order = ["Verify board cheap days with real airline prices", "Export dashboard data",
             "Notify verified cheap days", "Commit", "Fail when verification keeps failing"]
    assert [n for n in names if n in order] == order and names[-1] == order[-1]
    check, *middle, last = [s for s in steps if s.get("name") in order]
    assert check["continue-on-error"] is True and "farehunter.verify_airlines" in check["run"]
    assert all("if" not in s and "continue-on-error" not in s for s in middle)     # 其他步驟出錯照樣停
    assert last["if"] == f"steps.{check['id']}.outcome == 'failure'" and "exit 1" in last["run"]
    assert va.REPORT_PATH in next(s["run"] for s in steps if s.get("name") == "Commit")
