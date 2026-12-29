"""看板網頁不會執行外部來源塞進來的文字（2026-12-29）。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / "docs" / "index.html").read_text(encoding="utf-8")


def test_everything_the_page_loads_goes_through_clean():
    assert HTML.count("fetch(") == 2                                    # 多了新的資料檔也要過濾
    assert len(re.findall(r"\.json\(\)", HTML)) == len(re.findall(r"\.json\(\)\.then\(clean\)", HTML)) == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node")
def test_clean_removes_anything_that_could_become_html():
    js = HTML[HTML.index("// ==== CLEAN-JS BEGIN"):HTML.index("// ==== CLEAN-JS END ====")]
    bad = "<img src=x onerror=\"alert('1')\">&lt;`"
    normal = {"generated_at": "2026-12-29T00:17:00+00:00", "routes": [{"origin": "KHH", "carriers": "IT,GK", "price": 7336.0,
              "note": "同期低價（約 13,600）/ 3–7 晚・直飛", "ok": True, "none": None}], "empty": [], "n": 0}
    sent = {"carriers": bad, "deep": [{"x": [bad, 1, None]}], bad: "鍵也要"}
    out = subprocess.run(["node", "-e", f"{js}\nconsole.log(JSON.stringify([clean({json.dumps(sent)}), clean({json.dumps(normal)})]))"],
                         capture_output=True, text=True, check=True)
    cleaned, same = json.loads(out.stdout)
    assert not re.search(r"[<>&\"'`]", "".join(re.findall(r'"((?:[^"\\\\]|\\\\.)*)"', json.dumps(cleaned))))
    assert cleaned["deep"][0]["x"][1:] == [1, None] and "鍵也要" in cleaned.values()
    assert same == normal                                               # 正常資料一個字都不變
