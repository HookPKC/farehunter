"""一次性：用 iPhone（WebKit）與 Android（Chromium）模擬打開新舊 Google 連結並截圖。不用任何金鑰。"""
import base64
import io
import os
import sys
from urllib.parse import quote

from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from farehunter import google_links              # noqa: E402

KIX, OKA, NOFLY = ("KHH", "KIX", "2027-02-01", "2027-02-04"), ("KHH", "OKA", "2027-01-06", "2027-01-14"), ("KHH", "NGO", "2027-01-14", "2027-01-19")
old = "https://www.google.com/travel/flights?q=" + quote("Flights from KHH to KIX on 2027-02-01 through 2027-02-04")
shots = [("iphone_new", "iPhone 15", "webkit", google_links.booking_url(*KIX)), ("iphone_old", "iPhone 15", "webkit", old),
         ("android_new", "Pixel 7", "chromium", google_links.booking_url(*OKA)), ("iphone_nofly", "iPhone 15", "webkit", google_links.booking_url(*NOFLY))]
with sync_playwright() as p:
    for name, device, engine, url in shots:
        b = getattr(p, engine).launch()
        ctx = b.new_context(**p.devices[device], locale="zh-TW", timezone_id="Asia/Taipei")
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(9000)
            body = page.inner_text("body")
            keep = [x.strip() for x in body.split("\n") if x.strip()]
            print(f"  {name}：標題「{page.title()[:50]}」；有「直達」{'直達' in body}、有「轉機」{'轉機' in body}；文字：{' / '.join(keep)[:420]}")
            im = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
            im.thumbnail((520, 1100))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=62)
            data = base64.b64encode(buf.getvalue()).decode()
            for k in range(0, len(data), 4000):
                print(f"IMG|{name}|{k // 4000}|{data[k:k + 4000]}")
        except Exception as e:
            print(f"  {name}：失敗 {type(e).__name__} {str(e)[:160]}")
        b.close()
