"""正式環境只裝鎖死版本、附雜湊的套件（2026-12-29：monitor 每小時重裝套件，又拿得到所有金鑰）。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-test.txt"])
def test_every_package_is_pinned_with_hashes(name):
    text = re.sub(r"(?m)^#.*\n", "", (ROOT / name).read_text(encoding="utf-8"))
    entries = re.split(r"\n(?=\S)", text.strip())
    assert len(entries) >= 5                                            # 依賴的套件也要一起列
    for entry in entries:
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[\w.]+( \\\n    --hash=sha256:[0-9a-f]{64})+", entry), entry[:60]


def test_workflows_install_nothing_else():
    """workflow 不能再出現 `pip install 某套件`：那會裝到最新版，沒有鎖。"""
    allowed = {"-r requirements.txt", "-r requirements-test.txt", "-r requirements.txt -r requirements-test.txt",
               "-r requirements-fli.txt"}
    found = {}
    for f in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.lstrip().startswith("#"):
                found.update({args.strip(): f.name for args in re.findall(r"pip3? install ([^&|;\n]*)", line)})
    assert "-r requirements.txt" in found and set(found) <= allowed, found
