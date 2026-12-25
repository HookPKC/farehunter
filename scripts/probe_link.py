"""一次性：台灣住宅 IP＋iPhone 標頭打開新舊 Google 連結。不印網址與金鑰。"""
import base64
import io
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import brightdata_flights as bd, google_links              # noqa: E402

KEY = os.environ["ZENROWS_API_KEY"]
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
      "Version/18.5 Mobile/15E148 Safari/604.1")
H = {"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9"}
KIX, OKA = ("KHH", "KIX", "2027-02-01", "2027-02-04"), ("KHH", "OKA", "2027-01-06", "2027-01-14")


def old(o, d, a, b):
    return "https://www.google.com/travel/flights?q=" + quote(f"Flights from {o} to {d} on {a} through {b}")


def get(url, **extra):
    return requests.get("https://api.zenrows.com/v1/", timeout=(10, 120), headers=H,
                        params={"apikey": KEY, "url": url, "premium_proxy": "true", "proxy_country": "tw",
                                "custom_headers": "true", **extra})


def page(name, url):
    note = ""
    for _ in range(3):
        try:
            r = get(url)
        except requests.RequestException as e:
            note = type(e).__name__
            continue
        t = (re.search(r"<title[^>]*>([^<]*)", r.text) or [None, ""])[1]
        m = bd._RESULTS.search(r.text)
        try:
            pay = json.loads(m.group(1))
            rows = [x for i in (2, 3) if pay[i] for x in (pay[i][0] or [])]
        except (AttributeError, ValueError, IndexError):
            rows = []
        if rows:
            one = [x[1][0][-1] for x in rows if len(x[0][2]) == 1]
            labels = [x for x in re.findall(r'aria-label="([^"]{2,60})"', r.text) if "直達" in x or "轉機" in x][:4]
            return f"  {name}：標題「{t[:40]}」，{len(rows)} 個去程（直飛 {len(one)}），最低 {min(x[1][0][-1] for x in rows)}；標籤 {labels}"
        note = f"HTTP {r.status_code} 標題「{t[:40]}」 " + (re.sub(r"[^\x20-\x7e]", "", r.text[:160]).replace(KEY, "***") if r.status_code != 200 else "")
    return f"  {name}：{note}"


def shot(name, url):
    note = ""
    for _ in range(2):
        try:
            r = get(url, js_render="true", screenshot="true", wait=6000)
        except requests.RequestException as e:
            note = type(e).__name__
            continue
        if r.content[:4] == b"\x89PNG":
            im = Image.open(io.BytesIO(r.content)).convert("RGB")
            size = im.size
            im.thumbnail((900, 1400))
            b = io.BytesIO()
            im.save(b, "JPEG", quality=62)
            data = base64.b64encode(b.getvalue()).decode()
            for k in range(0, len(data), 4000):
                print(f"IMG|{name}|{k // 4000}|{data[k:k + 4000]}")
            return f"  截圖 {name}：{size}"
        note = f"HTTP {r.status_code} " + re.sub(r"[^\x20-\x7e]", "", r.text[:200]).replace(KEY, "***")
    return f"  截圖 {name} 失敗：{note}"


with ThreadPoolExecutor(2) as ex:
    jobs = [ex.submit(page, "iPhone 新連結 大阪", google_links.booking_url(*KIX)), ex.submit(page, "iPhone 舊連結 大阪", old(*KIX)),
            ex.submit(page, "iPhone 新連結 沖繩", google_links.booking_url(*OKA)), ex.submit(shot, "iphone_ua", google_links.booking_url(*KIX))]
    for j in jobs:
        print(j.result(), flush=True)
