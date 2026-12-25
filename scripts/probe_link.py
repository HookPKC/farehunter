"""一次性：給人點的 Google 連結，新（tfs 限直飛）舊（q=）開出來各是什麼。台灣住宅 IP；手機與桌機截圖。
只讀不寫；不印網址與金鑰。"""
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd, google_links     # noqa: E402

KEY = os.environ["ZENROWS_API_KEY"]
OUT = Path("shots")
OUT.mkdir(exist_ok=True)
TRIPS = [("KHH", "KIX", "2027-02-01", "2027-02-04"), ("KHH", "NGO", "2027-03-10", "2027-03-15"),
         ("KHH", "OKA", "2027-01-06", "2027-01-14")]
NOFLY = ("KHH", "NGO", "2027-01-14", "2027-01-19")


def old(o, d, a, b):
    return "https://www.google.com/travel/flights?q=" + quote(f"Flights from {o} to {d} on {a} through {b}")


def new(o, d, a, b):
    return f"https://www.google.com/travel/flights?tfs={google_links.nonstop_tfs(o, d, a, b)}"


def new_search(o, d, a, b):
    return f"https://www.google.com/travel/flights/search?tfs={google_links.nonstop_tfs(o, d, a, b)}"


LOCAL = "&hl=zh-TW&curr=TWD"


def zen(url, **extra):
    r = requests.get("https://api.zenrows.com/v1/", timeout=(10, 120),
                     params={"apikey": KEY, "url": url, "premium_proxy": "true", "proxy_country": "tw", **extra})
    return r


def ds1(page):
    m = bd._RESULTS.search(page)
    try:
        pay = json.loads(m.group(1))
    except (AttributeError, ValueError):
        return None
    rows = [r for i in (2, 3) if len(pay) > i and pay[i] for r in (pay[i][0] or [])]
    out = []
    for r in rows:
        try:
            out.append((r[1][0][-1], len(r[0][2])))
        except (IndexError, TypeError):
            pass
    return out


def text(name, url, trip):
    for attempt in range(3):
        try:
            r = zen(url)
        except requests.RequestException as e:
            note = type(e).__name__
            continue
        t = (re.search(r"<title[^>]*>([^<]*)", r.text) or [None, ""])[1]
        rows = ds1(r.text) if r.status_code == 200 else None
        if rows:
            one = [p for p, n in rows if n == 1]
            return (f"  {trip[0]}-{trip[1]} {trip[2][5:]}~{trip[3][5:]} {name}：標題「{t[:40]}」，{len(rows)} 個去程（直飛 {len(one)}、"
                    f"要轉機 {len(rows) - len(one)}），直飛最低 {min(one, default=None)}，全部最低 {min(p for p, _ in rows)}")
        note = f"HTTP {r.status_code}，標題「{t[:40]}」，沒有班次標記 {bd.no_flights(r.text)}"
    return f"  {trip[0]}-{trip[1]} {trip[2][5:]}~{trip[3][5:]} {name}：{note}"


def shot(name, url, mobile):
    size = {"window_width": 390, "window_height": 844} if mobile else {"window_width": 1280, "window_height": 900}
    for attempt in range(3):
        try:
            r = zen(url, js_render="true", screenshot="true", wait=6000, **size, **({"device": "mobile"} if mobile else {}))
        except requests.RequestException as e:
            note = type(e).__name__
            continue
        kind = r.headers.get("content-type", "")
        if r.status_code == 200 and r.content[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0"):
            (OUT / f"{name}.png").write_bytes(r.content)
            return f"  截圖 {name}：{len(r.content):,} bytes，花 {r.headers.get('X-Request-Cost')} 點"
        note = f"HTTP {r.status_code} {kind} {len(r.content):,} bytes " + re.sub(r"[^\x20-\x7e]", "", r.text[:160]).replace(KEY, "***")
    return f"  截圖 {name} 失敗：{note}"


import base64
import io

from PIL import Image

jobs = []
with ThreadPoolExecutor(2) as ex:                  # 免費方案同時最多 5 個請求，monitor 也會用到
    for name, url, mobile in (("1_old_mobile", old(*TRIPS[0]) + LOCAL, True), ("3_search_mobile", new_search(*TRIPS[0]) + LOCAL, True),
                              ("4_search_desktop", new_search(*TRIPS[0]) + LOCAL, False), ("5_nofly_mobile", new_search(*NOFLY) + LOCAL, True)):
        jobs.append(ex.submit(shot, name, url, mobile))
    for j in jobs:
        print(j.result(), flush=True)
for f in sorted(OUT.glob("*.png")):                # 只有 Google 的公開頁面；縮成 JPEG 印在紀錄裡
    im = Image.open(f).convert("RGB")
    im.thumbnail((900, 1400))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=62)
    data = base64.b64encode(b.getvalue()).decode()
    print(f"IMGHEAD|{f.stem}|{im.size}|{len(data)}")
    for k in range(0, len(data), 4000):
        print(f"IMG|{f.stem}|{k // 4000}|{data[k:k + 4000]}")
