"""一次性：看 ZenRows 額度查詢回什麼欄位（不扣點）。只印欄位名稱與型別、額度數字與週期結束時間。"""
import os
import requests

key = os.environ.get("ZENROWS_API_KEY", "").strip()
SHOW = ("credit", "usage", "limit", "period", "remaining", "percent", "status")


def walk(d, path=""):
    if isinstance(d, dict):
        for k, v in d.items():
            walk(v, f"{path}.{k}" if path else k)
    elif isinstance(d, list):
        print(f"  {path}: list[{len(d)}]")
        if d:
            walk(d[0], f"{path}[0]")
    else:
        show = any(w in path.lower() for w in SHOW) and not isinstance(d, str) or "period" in path.lower()
        print(f"  {path}: {type(d).__name__}{f' = {d}' if show else ''}")


try:
    r = requests.get("https://api.zenrows.com/v1/subscriptions/self/details",
                     headers={"X-API-Key": key}, timeout=30)
    print("HTTP", r.status_code)
    if r.status_code == 200:
        walk(r.json())
except requests.RequestException as e:
    print("連線錯誤", type(e).__name__)
