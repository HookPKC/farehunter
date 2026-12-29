#!/usr/bin/env python3
"""更新 requirements.txt、requirements-test.txt：整棵依賴樹鎖死版本，附上 PyPI 公布的雜湊。

為什麼鎖：monitor 每小時都重新安裝套件，又拿得到所有金鑰。沒鎖的時候永遠裝最新版，哪天某個套件被人動了手腳，
一小時內就會在我們這裡執行（2026-12-29 安全檢查）。附了雜湊，檔案內容對不上 pip 就拒裝。

用法：python scripts/update_requirements.py      （需要網路；改完跑完整測試再合併，見 RUNBOOK §3h）
只採用發布滿 COOL_DAYS 天的版本（惡意版本多半幾天內就會被發現下架）；有已公布漏洞的就停下來，不寫檔。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path

COOL_DAYS = 7
PYTHON = "3.12"               # 跟 .github/workflows 的 python-version 一樣
ROOT = Path(__file__).resolve().parents[1]
FILES = {"requirements.txt": (["requests", "PyYAML"], "主程式要的套件"),
         "requirements-test.txt": (["pytest"], "跑測試才要的套件")}


@cache
def release(name: str, version: str) -> tuple[datetime, list[str], list[str]]:
    """這一版的 (發布時間, 所有檔案的雜湊, 已公布的漏洞編號)。各種作業系統的檔案都要，本機也能裝。"""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as r:
        data = json.load(r)
    return (max(datetime.fromisoformat(u["upload_time_iso_8601"]) for u in data["urls"]),
            sorted({u["digests"]["sha256"] for u in data["urls"]}),
            [v["id"] for v in data.get("vulnerabilities", []) if not v.get("withdrawn")])


def resolve(names: list[str]) -> list[tuple[str, str]]:
    """這些套件加上它們依賴的，各自該裝哪一版（照 GitHub Actions 用的 PYTHON 算）。太新的排除掉再算一次。"""
    old_enough = datetime.now(timezone.utc) - timedelta(days=COOL_DAYS)
    skip: list[str] = []
    while True:
        with tempfile.TemporaryDirectory() as tmp:
            limits = Path(tmp) / "limits.txt"
            limits.write_text("\n".join(skip), encoding="utf-8")
            out = subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--quiet", "--ignore-installed",
                                  "--python-version", PYTHON, "--only-binary=:all:", "--target", f"{tmp}/x",
                                  "-c", str(limits), "--report", "-", *names],
                                 stdout=subprocess.PIPE, text=True, check=True).stdout
        found = [(p["metadata"]["name"], p["metadata"]["version"]) for p in json.loads(out)["install"]]
        fresh = [f"{n}!={v}" for n, v in found if release(n, v)[0] > old_enough]
        if not fresh:
            return sorted(found, key=lambda x: x[0].lower())
        print("發布不到", COOL_DAYS, "天，先不用：", "、".join(fresh).replace("!=", " "))
        skip += fresh


def main() -> int:
    texts = {}
    for path, (names, what) in FILES.items():
        lines = [f"# {what}，鎖死版本與雜湊。不要手改：跑 scripts/update_requirements.py 更新（RUNBOOK §3h）。"]
        for name, version in resolve(names):
            _, hashes, holes = release(name, version)
            if holes:
                print(f"停，沒有寫檔：{name} {version} 有已公布的漏洞 {'、'.join(holes)}")
                return 1
            lines += [f"{name}=={version} \\", *(f"    --hash=sha256:{h} \\" for h in hashes)]
            lines[-1] = lines[-1].removesuffix(" \\")
            print(f"{path}: {name} {version}（{len(hashes)} 個檔案）")
        texts[path] = "\n".join(lines) + "\n"
    for path, text in texts.items():
        (ROOT / path).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
