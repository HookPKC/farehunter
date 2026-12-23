"""config.yaml 的門檻與 sweep_alerts（2026-11-23 起八條線都用 Google 直飛實價重算過）。"""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from farehunter import seasonal                                     # noqa: E402

CFG = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text("utf-8"))


def _routes():
    return {f"{r['origin']}-{r['destination']}": r for r in CFG["routes"]}


def test_thresholds_recalculated_from_google_prices():
    got = {k: r["absolute_threshold"] for k, r in _routes().items()}
    assert got == {"TPE-NRT": 7800, "TPE-KIX": 6000, "KHH-NRT": 7500, "KHH-KIX": 8000,
                   "KHH-CTS": 12000, "KHH-FUK": 7100, "KHH-OKA": 5000, "KHH-NGO": 7700}


def test_every_route_alerts_on_sweep_prices():
    """門檻全部照實價定，巡檢查到的實價 ≤ 門檻都要發（否則新門檻只對快取價有作用）。"""
    assert [k for k, r in _routes().items() if not r.get("sweep_alerts")] == []


def test_seasonal_and_big_drop_ceiling_are_on_for_every_route():
    """ADR 0006：固定門檻換季會過期，八條線都靠同期低價補；大跌不超過門檻 1.25 倍。"""
    raw = CFG["defaults"]["seasonal"]
    assert set(raw) <= set(seasonal.Rule.__dataclass_fields__)     # 打錯鍵會被忽略，這裡先擋
    assert seasonal.rule_from(CFG["defaults"]) == seasonal.Rule()
    assert CFG["defaults"]["drop_max_ratio"] == 1.25
    assert [k for k, r in _routes().items() if "seasonal" in r or "drop_max_ratio" in r] == []
