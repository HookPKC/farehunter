"""Google Flights 網址：抓頁面用的（brightdata_flights.search_url）和給人點的（booking_url）共用同一套編碼。

**直飛＝去程和回程都直飛**。網址用 `tfs` 參數指定航線、日期和「最多轉機 0 次」，開出來只有去回都直飛的航班，
顯示的最低價跟我們通知、看板的實價是同一種。

2026-12-25 前給人點的連結是 `q=Flights from … to … on … through …`（自然語言），不能限定直飛：少數行程點進去
看到的是轉機回程的價格（KHH-KIX 02/01–02/04：12,102，去回都直飛是 14,485）。**不要改回往 q= 加自然語言**：
曾加過「for 1 adult economy class」，Google 會連目的地和日期都認不得。要控制人數、艙等，改 `nonstop_tfs`。

看板（docs/index.html 的 gfLink）是同樣編碼的 JavaScript 版，有測試鎖住兩邊逐字相同。
"""
from __future__ import annotations

import base64
from urllib.parse import quote


def nonstop_tfs(origin: str, dest: str, depart: str, ret: str) -> str:
    """Google Flights 網址的 tfs 參數：來回、1 位成人、經濟艙，去程和回程都只要直飛。

    內容是 protobuf，Google 沒有公開格式；這裡產生的跟 PyPI flights 0.11.1 逐字相同（有測試鎖住）。
    """
    def leg(a: str, b: str, day: str) -> bytes:
        body = (b"\x12\x0a" + day.encode()                      # 欄位 2：日期 YYYY-MM-DD
                + b"\x28\x00"                                    # 欄位 5：最多轉機 0 次
                + b"\x6a\x07\x08\x01\x12\x03" + a.encode()       # 欄位 13：出發機場
                + b"\x72\x07\x08\x01\x12\x03" + b.encode())      # 欄位 14：抵達機場
        return b"\x1a" + bytes([len(body)]) + body               # 欄位 3：一段航程

    raw = (b"\x08\x1c\x10\x02" + leg(origin, dest, depart) + leg(dest, origin, ret)
           + b"\x40\x01\x48\x01\x70\x01\x98\x01\x01")            # 1 位成人、經濟艙、來回
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def booking_url(origin: str, dest: str, depart: str, ret: str | None) -> str:
    """給人點的 Google Flights 連結（通知、行程追蹤）：只列去回都直飛的航班，中文、台幣。

    沒有回程日的（很舊的單程資料）沒辦法限定來回直飛，照舊用 q= 的寫法。"""
    if not ret:
        return ("https://www.google.com/travel/flights?q="
                + quote(f"Flights from {origin} to {dest} on {depart}"))
    return ("https://www.google.com/travel/flights/search?tfs=" + nonstop_tfs(origin, dest, depart, ret)
            + "&hl=zh-TW&curr=TWD")
