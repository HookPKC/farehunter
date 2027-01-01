"""SQLite storage for price observations and sent alerts."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import archive
from .models import Offer

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT,
    price       REAL NOT NULL,
    currency    TEXT NOT NULL,
    carriers    TEXT,
    stops       INTEGER,
    duration    TEXT,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_route
    ON observations (origin, destination, depart_date);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    price       REAL NOT NULL,
    reason      TEXT NOT NULL,
    sent_at     TEXT NOT NULL
);

-- 便宜日推播的去重紀錄（cheap_day_notify）。刻意不塞進 alerts：
-- alerts 的身分/抑制邏輯是為了三種 reason 調校過的（實測把噪音從每週 42 則
-- 降到 22 則），混進第四種語意會污染那套判斷。每個(航線,出發日)只留最新一次。
--
-- 也刻意寫在 SCHEMA 裡而不是用 CREATE TABLE IF NOT EXISTS 藏在方法內：
-- long_range 就是那樣長出來的，結果沒人知道它存在、累積 1,277 筆零讀者。
CREATE TABLE IF NOT EXISTS cheap_day_notices (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    price       REAL NOT NULL,
    notified_at TEXT NOT NULL,
    PRIMARY KEY (origin, destination, depart_date)
);

-- 外部 API 的用量帳本（每日每來源）。Bright Data 每月 5,000 次免費、用完即停：配速要知道
-- 本月已經用了多少（brightdata_flights.run_allowance）。寫在 prices.db 才會隨每輪 commit
-- 留下時間序列。requests＝送出的次數（含失敗，保守估算），ok＝拿到可解析頁面的次數。
-- 2026-11-09 起另記耗時，用來評估等待上限 60→120 秒值不值得（ADR 0004）：timeouts＝等不到
-- 回應的次數，slow_ok＝成功、但超過 60 秒（舊上限可能會丟掉）的次數，seconds＝總共花的秒數。
CREATE TABLE IF NOT EXISTS api_usage (
    provider TEXT NOT NULL,
    day      TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    ok       INTEGER NOT NULL DEFAULT 0,
    timeouts INTEGER NOT NULL DEFAULT 0,
    slow_ok  INTEGER NOT NULL DEFAULT 0,
    seconds  REAL    NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, day)
);

-- LINE 發送紀錄（notify.LineBudget 配速用）：每成功送出一則記一筆。mode＝broadcast
-- （給官方帳號所有好友）或 owner（只給擁有者）。配速只需要「今天廣播過幾次」，
-- 每月約 60 筆，不必清理。
-- quota_left＝這則送出後 LINE 回報的本月剩餘則數（查不到時 NULL），給看板的用量面板顯示。
CREATE TABLE IF NOT EXISTS line_sends (
    sent_at     TEXT NOT NULL,
    mode        TEXT NOT NULL,
    quota_left  INTEGER,
    -- 廣播的是哪條線、什麼價格（2026-11-26：同一條線 3 天內只廣播一次，除非再便宜 10%）。
    -- 便宜日推播與舊列沒有這些資訊。
    origin      TEXT,
    destination TEXT,
    price       REAL
);

-- 巡檢最近查過哪些行程（Bright Data 巡檢用，ADR 0004）。查到頁面卻沒有可寫入的直飛價
-- （那天沒有直飛、航空公司對不上）時 observations 裡不會留下任何東西，沒有這張表的話
-- 下一輪又會查同一趟、每小時白花一次額度。多久重查見 sweep_plan（ADR 0007）；紀錄留 7 天，讓冷門線
-- 記得哪些星期幾查了也沒有直飛（api_miss_trips）。每輪巡檢前刪掉更舊的，約一千多筆。
-- parsed＝看得出那天有沒有飛（頁面上有航班，或 Google 明說沒有班次）；驗證碼、改版這種失敗的頁面是 0。
-- official＝查的當下官網去回加總的估價（official_fares）；之後官網便宜 3% 以上就馬上重查。沒有就空著。
-- fails＝連續拿到幾次失敗的頁面（看得出結果就歸零）；越多次隔越久再試（sweep_plan.SweepPlan.resting）。
CREATE TABLE IF NOT EXISTS api_checks (
    provider    TEXT NOT NULL,
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    checked_at  TEXT NOT NULL,
    parsed      INTEGER NOT NULL DEFAULT 1,
    official    REAL,
    fails       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, origin, destination, depart_date, return_date)
);

-- 每次查詢是「替哪一組航空公司」查的（carrier 簽章）。警報驗證靠它判斷「24 小時內查過」
-- 算不算數：頁面只會留下全場最低與指定航空的直飛價，替樂桃查過的頁面答不了亞航的價格。
-- 2026-11-13：KHH-KIX 前一天替樂桃查過，隔天快取冒出亞航 8,120，被當成「查過了」直接以
-- 未驗證發出；5 小時後 Google 實價是 10,910。跟 api_checks 一起清（prune_api_checks）。
CREATE TABLE IF NOT EXISTS api_check_wants (
    provider    TEXT NOT NULL,
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    want        TEXT NOT NULL,
    checked_at  TEXT NOT NULL,
    PRIMARY KEY (provider, origin, destination, depart_date, return_date, want)
);

-- Picker 線索（calendar_hints.py）：google-flights2 日曆回的「出發日＋N 晚」最低價。**含轉機、
-- 沒有航空公司**，只用來決定巡檢先查哪幾天；價格、看板、警報、統計都不讀這張表。
CREATE TABLE IF NOT EXISTS calendar_hints (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    price       REAL NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (origin, destination, depart_date, return_date)
);

-- Kiwi 線索（kiwi_fares.py）：Kiwi 上去回都直飛的來回價。**不是 Google 的價格**，只用來決定巡檢先查
-- 哪幾天；價格、看板、警報、統計都不讀這張表。每段出發日整批換新，最多幾百筆。
CREATE TABLE IF NOT EXISTS kiwi_fares (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    price       REAL NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (origin, destination, depart_date, return_date)
);

-- 虎航官網日曆（tigerair_calendar.py）：每日**單程、未稅**最低價，同一格只在價格變了才寫一筆
-- （看特賣怎麼出現）。不是來回實價：價格、看板、警報、統計都不讀這張表。
CREATE TABLE IF NOT EXISTS tigerair_fares (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    price       REAL NOT NULL,
    updated_at  TEXT,
    fetched_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tigerair_fares
    ON tigerair_fares (origin, destination, depart_date, fetched_at);

-- 每輪 monitor 開始時記一筆（runner.run）。防重複 guard 讀這裡的最新時間：快取價改成「沒變就不寫」
-- （2026-11-23）之後，最新一筆 aviasales 觀測不再代表「上一輪什麼時候跑的」。
-- 自我檢查（health.self_check，2026-11-24）另外讀兩欄：google_requests＝這輪送出幾次 Google 實價
-- 查詢（Bright Data／google-flights2／ChocoData／ScrapingAnt 合計，跑完才寫；沒跑完是 NULL），
-- notify_failures＝這輪有幾則通知（警報、每日摘要）一個管道都沒送到。留最近 2 天。
CREATE TABLE IF NOT EXISTS monitor_runs (
    started_at      TEXT NOT NULL,
    google_requests INTEGER,
    notify_failures INTEGER NOT NULL DEFAULT 0
);

-- 免費額度回「點數不足」的紀錄（chocodata_flights.ColdSweeper，2026-11-24）。ChocoData 是一次性還是
-- 每月重置不確定：first_at＝第一次不足、last_at＝最近一次試還是不足；拿到頁面就刪掉這一列。
CREATE TABLE IF NOT EXISTS provider_exhaustion (
    provider TEXT PRIMARY KEY,
    first_at TEXT NOT NULL,
    last_at  TEXT NOT NULL
);

-- 使用者指定行程的專屬追蹤（trip_watch.py，2026-11-27）。不寫 observations：看板的航線清單取自那裡，
-- 追蹤的航線（例如高雄⇄熊本）會變成多出來的一條線。checks＝每次成功查詢（price NULL＝頁面正常但
-- 查不到直飛）；notices＝上次通知的價格（只留最新一筆）。
CREATE TABLE IF NOT EXISTS trip_watch_checks (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    checked_at  TEXT NOT NULL,
    price       REAL,
    carriers    TEXT
);
CREATE TABLE IF NOT EXISTS trip_watch_notices (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    sent_at     TEXT NOT NULL,
    price       REAL,
    PRIMARY KEY (origin, destination, depart_date, return_date)
);

-- Telegram 每日摘要（daily_digest.py）發過的台灣日期，一天只發一次。
CREATE TABLE IF NOT EXISTS digest_sends (
    day     TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
""" + archive.MANIFEST_DDL   # 封存檔的筆數帳本，定義與說明在 archive.py


#: 警報去重的「新消息」門檻：比已通知的最低價再便宜這麼多才重發
IMPROVEMENT_PCT = 10.0


def meaningfully_cheaper(price: float, base: float, pct: float = IMPROVEMENT_PCT) -> bool:
    """price 比 base 便宜 pct% 以上（含剛好 pct%）。"""
    return price <= base * (1 - pct / 100.0)


class Store:
    def __init__(self, path: str = "prices.db"):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        # migration: fare_class distinguishes cheapest-overall from full-service
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(observations)")]
        if "fare_class" not in cols:
            self.conn.execute(
                "ALTER TABLE observations ADD COLUMN fare_class TEXT DEFAULT 'any'")
        if "source" not in cols:
            # migration: source distinguishes aviasales cache from google real prices
            self.conn.execute(
                "ALTER TABLE observations ADD COLUMN source TEXT NOT NULL DEFAULT 'aviasales'")
        if "provider" not in cols:
            # migration: provider records the EXACT API behind each row so every
            # recommendation is traceable to serpapi/scrapedo/searchapi/travelpayouts
            self.conn.execute(
                "ALTER TABLE observations ADD COLUMN provider TEXT")
        # migration: alert trip identity。原本 dedup 只用 (route, depart),實測
        # 已有 6 個 (route, depart) 擁有 2–4 個不同回程日,不同行程會互相阻擋。
        # 全部允許 NULL:歷史列沒有這些資訊,且不得猜測回填。
        acols = [r[1] for r in self.conn.execute("PRAGMA table_info(alerts)")]
        for col, ddl in (
            ("return_date", "ALTER TABLE alerts ADD COLUMN return_date TEXT"),
            ("carrier_signature",
             "ALTER TABLE alerts ADD COLUMN carrier_signature TEXT"),
            ("price_source", "ALTER TABLE alerts ADD COLUMN price_source TEXT"),
            ("price_status", "ALTER TABLE alerts ADD COLUMN price_status TEXT"),
            ("reference_price",
             "ALTER TABLE alerts ADD COLUMN reference_price REAL"),
            ("reference_observed_at",
             "ALTER TABLE alerts ADD COLUMN reference_observed_at TEXT"),
        ):
            if col not in acols:
                self.conn.execute(ddl)
        # migration: long_range 是已移除的 SearchApi 長程日曆層留下的表——2026-07-18
        # 一分鐘內寫進 1,277 筆後就沒有任何讀者（HANDOFF §1）。使用者 2026-10-26 同意
        # 刪除；資料仍在 git 歷史的 prices.db 裡（checkout 2026-10-26 以前的版本）。
        # 寫明 main.：此時封存檔還沒 attach，但不靠呼叫順序保證只刪主檔的表。
        self.conn.execute("DROP TABLE IF EXISTS main.long_range")
        # migration: api_checks.parsed（2026-11-01）。舊列沒有這個資訊，當成有解析到。
        ccols = [r[1] for r in self.conn.execute("PRAGMA table_info(api_checks)")]
        if "official" not in ccols:
            self.conn.execute("ALTER TABLE api_checks ADD COLUMN official REAL")
        if "fails" not in ccols:
            self.conn.execute("ALTER TABLE api_checks ADD COLUMN fails INTEGER NOT NULL DEFAULT 0")
        if "parsed" not in ccols:
            self.conn.execute(
                "ALTER TABLE api_checks ADD COLUMN parsed INTEGER NOT NULL DEFAULT 1")
        # migration: api_usage 的耗時欄位（2026-11-09）。舊列沒有這些資訊，記 0。
        ucols = [r[1] for r in self.conn.execute("PRAGMA table_info(api_usage)")]
        for col, kind in (("timeouts", "INTEGER"), ("slow_ok", "INTEGER"), ("seconds", "REAL")):
            if col not in ucols:
                self.conn.execute(
                    f"ALTER TABLE api_usage ADD COLUMN {col} {kind} NOT NULL DEFAULT 0")
        # migration: line_sends.quota_left（2026-11-11，用量面板）。舊列沒有這個資訊。
        lcols = [r[1] for r in self.conn.execute("PRAGMA table_info(line_sends)")]
        if "quota_left" not in lcols:
            self.conn.execute("ALTER TABLE line_sends ADD COLUMN quota_left INTEGER")
        # migration: line_sends 的航線與價格（2026-11-26，同線 3 天只廣播一次）。舊列沒有這些資訊。
        for col, kind in (("origin", "TEXT"), ("destination", "TEXT"), ("price", "REAL")):
            if col not in lcols:
                self.conn.execute(f"ALTER TABLE line_sends ADD COLUMN {col} {kind}")
        # migration: monitor_runs 的自我檢查欄位（2026-11-24）。舊列沒有這些資訊：查詢數 NULL、通知失敗 0。
        mcols = [r[1] for r in self.conn.execute("PRAGMA table_info(monitor_runs)")]
        if "google_requests" not in mcols:
            self.conn.execute("ALTER TABLE monitor_runs ADD COLUMN google_requests INTEGER")
        if "notify_failures" not in mcols:
            self.conn.execute(
                "ALTER TABLE monitor_runs ADD COLUMN notify_failures INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()
        # 一開檔就核對封存檔（ADR 0002）。所有 writer（monitor／FSC／Verify／
        # cheap_day_notify）都在打任何付費 API 之前建 Store，封存檔不完整時在
        # 這裡就停，不會先花掉額度、最後才在 export 報錯把結果丟掉。也確保
        # view 一定建在交易之外（建在交易裡的 TEMP VIEW 會隨 rollback 消失）。
        archive.attach(self.conn)

    def close(self):
        self.conn.close()

    # ---- observations ------------------------------------------------------
    def record(self, offer: Offer, observed_at: str | None = None) -> None:
        """observed_at 預設是寫入當下；Bright Data 傳本輪的 now，讓它「24 小時內查過」的
        判斷全部用同一個時鐘（HANDOFF §3b）。"""
        self.conn.execute(
            """INSERT INTO observations
               (origin, destination, depart_date, return_date, price,
                currency, carriers, stops, duration, observed_at, fare_class,
                source, provider)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (offer.origin, offer.destination, offer.depart_date,
             offer.return_date, offer.price, offer.currency,
             offer.carriers, offer.stops, offer.duration,
             observed_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
             offer.fare_class, offer.source, offer.provider),
        )
        self.conn.commit()

    def route_stats(self, origin: str, destination: str) -> dict:
        """整條航線的歷史統計（跨所有出發日）。供 new_low 使用。

        「這條航線史上最便宜」是一個極值事件——罕見、明確、值得打擾使用者。
        實測 5 週只觸發 3 次。這個語意必須用整條航線的資料才成立；改成單日
        基準會讓它退化成「這個日期又刷新自己的紀錄」，實測暴增到 147 次。

        「整條航線」包含已封存的歷史，所以讀 observations_all（見 archive.py）。
        刻意 fail-closed、不包 try/except：封存檔不完整時少算歷史會讓 new_low
        誤發，寧可整輪失敗（ADR 0002 決定 6）。health 是唯一 fail-open 的讀者。
        """
        archive.attach(self.conn)
        row = self.conn.execute(
            """SELECT COUNT(*) AS n, MIN(price) AS min_price, AVG(price) AS avg_price
               FROM observations_all WHERE origin=? AND destination=? AND fare_class='any'""",
            (origin, destination),
        ).fetchone()
        median = None
        if row["n"]:
            prices = [r["price"] for r in self.conn.execute(
                "SELECT price FROM observations_all WHERE origin=? AND destination=? "
                "AND fare_class='any' ORDER BY price",
                (origin, destination))]
            mid = len(prices) // 2
            median = prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2
        return {"n": row["n"], "min": row["min_price"],
                "avg": row["avg_price"], "median": median}

    def route_stats_by_date(self, origin: str, destination: str) -> dict:
        """每個出發日各自的歷史統計：{depart_date: {n, min, avg, median}}。供 big_drop 使用。

        big_drop 問的是「這一天相對於它自己平常的價格，是不是反常地便宜」，
        所以基準必須是單日。原本比的是整條航線的中位數，但同一條航線不同出發
        日的均價差距極大——TPE→KIX 從 5,853 到 45,862（7.8 倍），TPE→NRT 從
        6,019 到 25,354（4.2 倍）。淡旺季混算出的中位數對任何一天都不具代表性：
        實測 100 則 big_drop 通知，100 則的價格都高於該航線設定的門檻。

        歷史不足 min_history 的出發日不觸發 big_drop（absolute 與 new_low
        不受影響），這正是期望行為。

        刻意只讀現行的 observations：封存的是出發日已過 30 天的列，而
        big_drop 只拿未來出發日來查，那些日期一筆都不會被封存。
        """
        out: dict[str, dict] = {}
        cur_date: Optional[str] = None
        prices: list[float] = []

        def _flush() -> None:
            if cur_date is None or not prices:
                return
            n = len(prices)
            mid = n // 2
            median = prices[mid] if n % 2 else (prices[mid - 1] + prices[mid]) / 2
            out[cur_date] = {"n": n, "min": prices[0],
                             "avg": sum(prices) / n, "median": median}

        # 依 (depart_date, price) 排序 → 同一天的價格已排好，中位數直接取中間值
        for row in self.conn.execute(
                """SELECT depart_date, price FROM observations
                   WHERE origin=? AND destination=? AND fare_class='any'
                   ORDER BY depart_date, price""",
                (origin, destination)):
            if row["depart_date"] != cur_date:
                _flush()
                cur_date, prices = row["depart_date"], []
            prices.append(row["price"])
        _flush()
        return out

    # ---- alert dedup ---------------------------------------------------------
    def latest_itinerary_google(self, *, origin: str, destination: str,
                                depart_date: str, return_date: str | None,
                                stops: int, fare_class: str, currency: str,
                                not_after: str):
        """同航程、observed_at 不晚於 not_after 的最新一筆 google 觀測。

        供 Alert 的價格狀態解析使用（見 price_state）。比對鍵刻意保守:
        route + 去回程日 + stops + fare_class + currency 全等,carrier 由
        呼叫端以 carrier_signature 再比一次(本查詢不做 carrier 過濾,因為
        carriers 欄位可能是逗號組合,字串比對不可靠)。

        return_date 為 None 時直接回 None——單程無法與來回總價相比。
        """
        if not return_date:
            return None
        return self.conn.execute(
            """SELECT id, origin, destination, depart_date, return_date, price,
                      currency, carriers, stops, fare_class, source, provider,
                      observed_at
               FROM observations
               WHERE origin=? AND destination=? AND depart_date=? AND return_date=?
                 AND stops=? AND fare_class=? AND currency=? AND source='google'
                 AND observed_at <= ?
               ORDER BY observed_at DESC, id DESC LIMIT 1""",
            (origin, destination, depart_date, return_date, stops, fare_class,
             currency, not_after),
        ).fetchone()

    #: 抑制窗（天）。舊版是 24 小時（CONFLICT 72 小時），意思是「同一天內不重複」,
    #: 但過了窗又 1 分鐘,一模一樣的價格就再叫一次。實測 TPE→NRT 2026-09-15 在
    #: 07-29~08-04 連續六天收到同一個 5,623；220 則通知只涵蓋 56 個行程（平均每
    #: 個行程被叫 3.9 次,最慘的一個 24 次）。價格沒變就不是新消息,窗改長。
    SUPPRESS_DAYS = 30

    #: dedup 分桶。verified 自成一桶——「已驗證」比「疑似」更有把握,值得再說
    #: 一次。unverified 與 conflict 共用一桶:兩者的差別只在於當下有沒有一筆
    #: 落在 48 小時參考窗內的 Google 觀測,價格本身沒有變。實測 TPE→NRT
    #: 2026-09-17 的 5,963 就是因為 status 在這兩者間擺動而重複發了 5 次。
    _UNCONFIRMED = ("unverified", "conflict")

    @classmethod
    def _status_bucket(cls, price_status: str | None) -> tuple[str, tuple]:
        """回傳 (SQL 條件片段, 參數)。片段只由本方法的字面量組成,不含外部輸入。"""
        if price_status is None:
            return "price_status IS NULL", ()          # 歷史列:僅與 NULL 相符
        if price_status.lower() == "verified":
            return "LOWER(price_status) = ?", ("verified",)
        return "LOWER(price_status) IN (?, ?)", cls._UNCONFIRMED

    @staticmethod
    def _reason_bucket(reason: str | None) -> tuple[str, tuple]:
        """new_low 自成一桶；其餘（含 NULL 歷史列）共用一桶。

        片段只由本方法的字面量組成,不含外部輸入。
        """
        if (reason or "").lower() == "new_low":
            return "LOWER(reason) = ?", ("new_low",)
        return "(reason IS NULL OR LOWER(reason) <> ?)", ("new_low",)

    def _alert_scope(self, origin: str, destination: str, depart_date: str, *,
                     return_date: str | None, carrier_signature: str | None,
                     price_status: str | None, within_hours: int) -> tuple[str, tuple]:
        """同一行程、同一狀態桶、窗內的警報（SQL 條件, 參數）。
        條件只由字面量與 _status_bucket 的片段組成，不含外部輸入。"""
        status_clause, status_params = self._status_bucket(price_status)
        return (f"origin=? AND destination=? AND depart_date=?"
                f" AND return_date IS ? AND carrier_signature IS ?"
                f" AND {status_clause} AND sent_at >= datetime('now', ?)",
                (origin, destination, depart_date, return_date,
                 carrier_signature, *status_params, f"-{within_hours} hours"))

    #: 同一條線、同一出發日（不管回程與航空）幾天內只發一次，除非再便宜 IMPROVEMENT_PCT
    DEPARTURE_SUPPRESS_DAYS = 7
    #: 各自一桶、不跟其他理由互相擋的警報理由（史上最低；傳統航空特價跟廉航低價是兩回事）
    OWN_BUCKET_REASONS = ("new_low", "full_drop")
    #: 同一波便宜：同一條線、出發日前後 WAVE_AROUND_DAYS 天的，WAVE_SUPPRESS_DAYS 天內只說一次，除非再便宜 WAVE_PCT%
    WAVE_AROUND_DAYS, WAVE_SUPPRESS_DAYS, WAVE_PCT = 14, 7, 5.0

    @classmethod
    def _shared_bucket(cls, reason: str | None) -> tuple[str, tuple]:
        """會互相擋的警報理由（SQL 條件, 參數）：OWN_BUCKET_REASONS 各算各的，其他理由共用一桶。"""
        own = cls.OWN_BUCKET_REASONS
        if reason in own:
            return "reason=?", (reason,)
        return f"(reason IS NULL OR reason NOT IN ({','.join('?' * len(own))}))", own

    def departure_alert_floor(self, origin: str, destination: str, depart_date: str, *,
                              reason: str | None = None,
                              within_days: int | None = None) -> float | None:
        """同一條線、同一出發日、同一個理由桶，近 within_days 天通知過的最低價；沒有就 None。

        2026-11-23：同一天出發、回程差一天的兩趟，照行程去重是兩則（KHH-NGO 11/25 出發 7,610 與
        7,210、KHH-FUK 11/25 出發 6,781 兩次），對收的人是同一個消息。runner 用這個再擋一層。
        """
        days = self.DEPARTURE_SUPPRESS_DAYS if within_days is None else within_days
        bucket, params = self._shared_bucket(reason)
        row = self.conn.execute(
            f"""SELECT MIN(price) FROM alerts
                WHERE origin=? AND destination=? AND depart_date=? AND {bucket}
                  AND sent_at >= datetime('now', ?)""",
            (origin, destination, depart_date, *params, f"-{days} days")).fetchone()
        return row[0]

    def wave_told(self, origin: str, destination: str, depart_date: str, price: float, *,
                  reason: str | None = None, within_days: int = WAVE_SUPPRESS_DAYS) -> bool:
        """同一波便宜說過了：差不多時間出發的近 within_days 天通知過，這次沒有再便宜 WAVE_PCT%。理由分桶同上。

        2026-12-30 桃園飛東京降價，一天發了 13 則，每個出發日一則，其實是同一個消息；通知本來就會列同價位的其他日期。
        只看「已驗證」的：快取價可能是假的，不能拿來讓真的便宜票安靜一週。"""
        bucket, params = self._shared_bucket(reason)
        floor = self.conn.execute(
            f"""SELECT MIN(price) FROM alerts
                WHERE origin=? AND destination=? AND {bucket} AND price_status='verified'
                  AND depart_date BETWEEN date(?, ?) AND date(?, ?) AND sent_at >= datetime('now', ?)""",
            (origin, destination, *params, depart_date, f"-{self.WAVE_AROUND_DAYS} days",
             depart_date, f"+{self.WAVE_AROUND_DAYS} days", f"-{within_days} days")).fetchone()[0]
        return floor is not None and not meaningfully_cheaper(price, floor, self.WAVE_PCT)

    def told_floor(self, origin: str, destination: str, depart_date: str, return_date: str) -> float | None:
        """同一天出發近 DEPARTURE_SUPPRESS_DAYS 天、或同一趟近 SUPPRESS_DAYS 天通知過的最低價，不分航空公司；
        沒通知過就 None。給巡檢排順序用：沒有比它再便宜一截的，查到了也不會再發。"""
        bucket, params = self._shared_bucket(None)
        row = self.conn.execute(
            f"""SELECT MIN(price) FROM alerts
                WHERE origin=? AND destination=? AND depart_date=? AND {bucket}
                  AND (sent_at >= datetime('now', ?) OR (return_date=? AND sent_at >= datetime('now', ?)))""",
            (origin, destination, depart_date, *params, f"-{self.DEPARTURE_SUPPRESS_DAYS} days",
             return_date, f"-{self.SUPPRESS_DAYS} days")).fetchone()
        return row[0]

    def verified_alert_floor(self, origin: str, destination: str, depart_date: str, *,
                             return_date: str | None,
                             carrier_signature: str | None) -> float | None:
        """同一行程 30 天內用「已驗證」通知過的最低價（不分警報理由）；沒有就 None。

        給 runner 在發「未驗證／衝突」警報前判斷是不是降級（runner._downgrade_without_news）：
        已用 Google 實價通知過的行程，之後驗證落空（Bright Data 逾時、只查到別家航空公司、
        沒設金鑰）只能以未驗證發出時，沒有比這個價格再便宜一截就不是新消息。不分理由：
        已驗證 new_low 8,000 之後，未驗證 big_drop 8,500 是同一趟、還更貴，也不是新消息。
        """
        where, params = self._alert_scope(
            origin, destination, depart_date, return_date=return_date,
            carrier_signature=carrier_signature, price_status="verified",
            within_hours=self.SUPPRESS_DAYS * 24)
        row = self.conn.execute(
            f"SELECT MIN(price) AS price FROM alerts WHERE {where}", params).fetchone()
        return row["price"]

    def recently_alerted(self, origin: str, destination: str,
                         depart_date: str, price: float,
                         within_hours: int = SUPPRESS_DAYS * 24,
                         improvement_pct: float = IMPROVEMENT_PCT,
                         *, return_date: str | None = None,
                         carrier_signature: str | None = None,
                         price_status: str | None = None,
                         reference_price: float | None = None,
                         reason: str | None = None) -> bool:
        """True 表示「已通知過同一行程且沒有更好的消息」,應跳過。

        identity 至少為 (origin, destination, depart_date, return_date,
        carrier_signature, price_status)。不同回程日、不同 carrier、不同狀態
        各自獨立 dedup,不互相阻擋。

        **價格基準**取窗內最便宜的已通知價,不是最近一則。否則價格在窗內來回
        波動時（8000 → 7000 → 7600）會把基準推回較貴的那一筆,同一個行程又能
        重新通知一輪。

        **參考價基準**必須另外取最近一則,不能跟價格基準共用同一列。共用會導致
        永不收斂:新寫入的 alert 價格較貴,永遠不會成為新的「最便宜」基準列,
        於是參考價的比較對象被凍結在舊值,一組完全靜止的 (價格, 參考價) 每輪
        都會判定為「參考價有意義變化」而重發。實測連問 6 次會發 6 次。

        **new_low 自成一桶**（reason 參數）。它是「這條航線史上最便宜」的極值
        事件,5 週只出現數次,卻最容易被每天都可能觸發的 absolute 壓掉——窗拉到
        30 天之後,一則 absolute 會讓接下來 30 天的 new_low 全部消失,除非再便宜
        10%。其餘 reason 仍共用一桶,避免同一個價格換個理由再吵一次。

        向後相容:歷史列的 return_date / carrier_signature 為 NULL,SQL 等值
        比對自然不會匹配帶有明確行程的新 alert——即舊資料不會錯誤抑制新的明確
        行程(規格要求)。不猜測回填舊列。

        允許重新通知:價格較基準改善 >= improvement_pct、狀態改變(例如升級為
        verified)、或 CONFLICT 的參考價出現同等幅度的變化。

        降級（已用 verified 通知過，之後只能以 unverified／conflict 發）不在這裡擋：
        runner 先驗證、到發送前才用 verified_alert_floor 判斷——實價可能已經大跌而快取
        還沒跟上，在驗證前就擋會讓真正的新低價永遠發不出去。
        """
        where, params = self._alert_scope(
            origin, destination, depart_date, return_date=return_date,
            carrier_signature=carrier_signature, price_status=price_status,
            within_hours=within_hours)
        reason_clause, reason_params = self._reason_bucket(reason)
        where, params = f"{where} AND {reason_clause}", (*params, *reason_params)

        cheapest = self.conn.execute(
            f"SELECT price FROM alerts WHERE {where}"
            " ORDER BY price ASC, sent_at DESC LIMIT 1", params).fetchone()
        if cheapest is None:
            return False
        if meaningfully_cheaper(price, cheapest["price"], improvement_pct):
            return False                      # 比已通知的最低價再便宜一截 → 重新通知

        latest = self.conn.execute(
            f"SELECT reference_price FROM alerts WHERE {where}"
            " ORDER BY sent_at DESC, id DESC LIMIT 1", params).fetchone()
        prev_ref, new_ref = latest["reference_price"], reference_price
        if prev_ref and new_ref and \
                abs(new_ref - prev_ref) >= prev_ref * (improvement_pct / 100.0):
            return False                      # 參考價相對「上一則」有意義變化 → 重新通知
        return True

    def record_api_usage(self, provider: str, day: str, *, ok: bool, timeout: bool = False,
                         slow_ok: bool = False, seconds: float = 0.0) -> None:
        """記一次請求。timeout／slow_ok／seconds 給評估等待上限用（ADR 0004）。"""
        self.conn.execute(
            """INSERT INTO api_usage (provider, day, requests, ok, timeouts, slow_ok, seconds)
               VALUES (?, ?, 1, ?, ?, ?, ?)
               ON CONFLICT(provider, day) DO UPDATE SET
                 requests = requests + 1, ok = ok + excluded.ok,
                 timeouts = timeouts + excluded.timeouts,
                 slow_ok = slow_ok + excluded.slow_ok,
                 seconds = seconds + excluded.seconds""",
            (provider, day, int(ok), int(timeout), int(slow_ok), float(seconds)))
        self.conn.commit()

    def api_usage_since(self, provider: str, first_day: str) -> int:
        """first_day（含）之後送出的總次數。"""
        row = self.conn.execute(
            "SELECT COALESCE(SUM(requests), 0) FROM api_usage WHERE provider=? AND day>=?",
            (provider, first_day)).fetchone()
        return int(row[0])

    def record_line_send(self, sent_at: str, mode: str, quota_left: int | None = None, *,
                         origin: str | None = None, destination: str | None = None,
                         price: float | None = None) -> None:
        self.conn.execute(
            "INSERT INTO line_sends (sent_at, mode, quota_left, origin, destination, price)"
            " VALUES (?, ?, ?, ?, ?, ?)", (sent_at, mode, quota_left, origin, destination, price))
        self.conn.commit()

    def route_broadcast_floor(self, origin: str, destination: str, since: str) -> float | None:
        """since 之後這條線廣播給朋友的最低價；沒廣播過回 None。"""
        row = self.conn.execute(
            "SELECT MIN(price) FROM line_sends WHERE mode='broadcast' AND origin=? AND destination=?"
            " AND price IS NOT NULL AND julianday(sent_at) >= julianday(?)",
            (origin, destination, since)).fetchone()
        return None if row is None or row[0] is None else float(row[0])

    def line_sends_since(self, mode: str, since: str) -> int:
        """since（含）之後送出的 mode 則數。用 julianday 比，不靠字串格式。"""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM line_sends WHERE mode=? "
            "AND julianday(sent_at) >= julianday(?)", (mode, since)).fetchone()
        return int(row[0])

    def google_rows_at(self, observed_at: str, providers: tuple[str, ...],
                       fare_class: str = "any") -> list:
        """這一輪（observed_at 剛好等於這個時間戳）由巡檢供應商寫入的直飛 Google 實價。
        fare_class：'any'（全場最低）或 'full'（傳統航空最低）。"""
        marks = ",".join("?" * len(providers))
        return self.conn.execute(
            f"""SELECT origin, destination, depart_date, return_date, price, currency, carriers,
                       stops, provider
                FROM observations
                WHERE observed_at=? AND source='google' AND fare_class=? AND stops=0
                  AND provider IN ({marks}) AND return_date IS NOT NULL AND return_date != ''
                ORDER BY price""", (observed_at, fare_class, *providers)).fetchall()

    def google_rows_between(self, after: str, until: str, providers: tuple[str, ...],
                            fare_class: str = "any") -> list:
        """(after, until] 之間由這些供應商寫入的直飛 Google 實價，帶 observed_at。給巡檢警報看
        「別的排程剛查到的價格」用（SerpAPI／Scrape.do，見 runner.EXTERNAL_PROVIDERS）。"""
        marks = ",".join("?" * len(providers))
        return self.conn.execute(
            f"""SELECT origin, destination, depart_date, return_date, price, currency, carriers,
                       stops, provider, observed_at
                FROM observations
                WHERE julianday(observed_at) > julianday(?) AND julianday(observed_at) <= julianday(?)
                  AND source='google' AND fare_class=? AND stops=0
                  AND provider IN ({marks}) AND return_date IS NOT NULL AND return_date != ''
                ORDER BY price""", (after, until, fare_class, *providers)).fetchall()

    def recent_trip_prices(self, origin: str, destination: str, depart_from: str, depart_to: str,
                           since: str, before: str, min_nights: int, max_nights: int) -> list[float]:
        """同期行情（seasonal）：recent_trips 的價格那一欄。"""
        return [price for _, price in self.recent_trips(origin, destination, depart_from, depart_to,
                                                        since, before, min_nights, max_nights)]

    def recent_trips(self, *where, **which) -> list[tuple[str, float]]:
        """latest_trips 的 [(出發日, 價格)]。"""
        return [(dep, price) for dep, _, price in self.latest_trips(*where, **which)]

    def latest_trips(self, origin: str, destination: str, depart_from: str, depart_to: str,
                     since: str, before: str, min_nights: int, max_nights: int, *,
                     fare_class: str = "any", skip: tuple[str, ...] = ()) -> list[tuple[str, str, float]]:
        """出發日在 [depart_from, depart_to] 的各趟 [(去程日, 回程日, 價格)]，取 [since, before) 內**最近一次**查到的
        最低直飛 Google 實價。住 min～max 晚、出發日至少在觀測日 2 天後（跟警報條件一樣）。fare_class：any 全場
        最低、full 傳統航空最低；skip：最低的是這些航空公司時不算（算廉航行情時跳過傳統航空）。

        不含 before 當下：要拿來判斷的那一筆不能算進自己的行情裡。"""
        rows = self.conn.execute(
            f"""SELECT depart_date, return_date, price FROM (
                 SELECT depart_date, return_date, price, ROW_NUMBER() OVER (
                          PARTITION BY depart_date, return_date
                          ORDER BY julianday(observed_at) DESC) AS rk
                 FROM (SELECT depart_date, return_date, observed_at, MIN(price) AS price
                       FROM observations
                       WHERE origin=? AND destination=? AND source='google' AND fare_class=?
                         AND stops=0 AND return_date IS NOT NULL AND return_date != ''
                         AND depart_date BETWEEN ? AND ?
                         AND julianday(return_date) - julianday(depart_date) BETWEEN ? AND ?
                         AND depart_date >= date(observed_at, '+2 day')
                         AND julianday(observed_at) >= julianday(?)
                         AND julianday(observed_at) < julianday(?)
                         AND COALESCE(carriers, '') NOT IN ({",".join("?" * len(skip))})
                       GROUP BY depart_date, return_date, observed_at))
               WHERE rk = 1""",
            (origin, destination, fare_class, depart_from, depart_to, min_nights, max_nights, since, before,
             *skip)).fetchall()
        return [tuple(r) for r in rows]

    def google_rows_since(self, origin: str, destination: str, depart_date: str,
                          return_date: str, since: str, *, provider: str) -> list:
        """同一行程在 since 之後、某個供應商寫入的 Google 實價，最新的在前。"""
        return self.conn.execute(
            """SELECT price, currency, carriers, stops, fare_class, observed_at
               FROM observations
               WHERE origin=? AND destination=? AND depart_date=? AND return_date=?
                 AND source='google' AND provider=?
                 AND julianday(observed_at) >= julianday(?)
               ORDER BY julianday(observed_at) DESC, id DESC""",
            (origin, destination, depart_date, return_date, provider, since)).fetchall()

    def record_api_check(self, provider: str, origin: str, destination: str,
                         depart_date: str, return_date: str, checked_at: str,
                         *, parsed: bool = True, want: str | None = None,
                         official: float | None = None) -> None:
        """記下拿過這趟的頁面；want＝這次是替哪一組航空公司查的（carrier 簽章，沒有就不記）；
        official＝當下官網去回加總的估價（沒有就空著）。同一輪（checked_at 相同）馬上再查又失敗，不算多失敗一次。"""
        if want:
            self.conn.execute(
                """INSERT INTO api_check_wants VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(provider, origin, destination, depart_date, return_date, want)
                   DO UPDATE SET checked_at = excluded.checked_at""",
                (provider, origin, destination, depart_date, return_date, want, checked_at))
        self.conn.execute(
            """INSERT INTO api_checks
                 (provider, origin, destination, depart_date, return_date, checked_at, parsed, official, fails)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(provider, origin, destination, depart_date, return_date)
               DO UPDATE SET checked_at = excluded.checked_at, parsed = excluded.parsed,
                             official = COALESCE(excluded.official, official),
                             fails = CASE WHEN excluded.parsed THEN 0
                                          WHEN excluded.checked_at = checked_at THEN MAX(fails, 1)
                                          ELSE MAX(fails, 1 - parsed) + 1 END""",
            (provider, origin, destination, depart_date, return_date, checked_at, int(parsed), official,
             int(not parsed)))
        self.conn.commit()

    def api_checked_since(self, provider: str, origin: str, destination: str,
                          depart_date: str, return_date: str, since: str, *,
                          parsed_only: bool = False) -> bool:
        """since 之後這個供應商拿過這趟的頁面。parsed_only：只算看得出結果的（parsed=1）。"""
        return self.conn.execute(
            f"""SELECT 1 FROM api_checks
               WHERE provider=? AND origin=? AND destination=? AND depart_date=?
                 AND return_date=? AND julianday(checked_at) >= julianday(?)
                 {"AND parsed=1" if parsed_only else ""}""",
            (provider, origin, destination, depart_date, return_date, since)
        ).fetchone() is not None

    def failed_pages(self, provider: str, origin: str, destination: str,
                     depart_date: str, return_date: str) -> tuple[int, float] | None:
        """這個供應商最近一次查這趟時頁面看不出結果（驗證頁、首頁之類）→ (連續幾次了, 那次的 julianday)；
        最近一次看得出來、或沒查過 → None。"""
        row = self.conn.execute(
            """SELECT MAX(fails, 1), julianday(checked_at) FROM api_checks
               WHERE provider=? AND origin=? AND destination=? AND depart_date=? AND return_date=? AND parsed=0""",
            (provider, origin, destination, depart_date, return_date)).fetchone()
        return None if row is None else (int(row[0]), float(row[1]))

    def trip_looks(self, origin: str, destination: str, since: str) -> dict:
        """since 之後每一趟最近一次查到什麼，不分哪一家查的：
        {(去程日, 回程日): (julianday, 最低直飛實價或 None, 官網估價或 None)}。

        價格 None＝最近一次查的時候沒有去回都直飛的班次。官網估價是最近一次記在 api_checks 的（SerpAPI、
        Scrape.do 不記）。失敗的頁面看不出結果，不算。"""
        out: dict = {}
        for dep, ret, at, price in self.conn.execute(
                """SELECT depart_date, return_date, at, MIN(price) FROM (
                     SELECT depart_date, return_date, price, julianday(observed_at) AS at,
                            MAX(julianday(observed_at)) OVER (PARTITION BY depart_date, return_date) AS newest
                     FROM observations
                     WHERE origin=? AND destination=? AND source='google' AND fare_class='any' AND stops=0
                       AND return_date IS NOT NULL AND return_date != ''
                       AND julianday(observed_at) >= julianday(?))
                   WHERE at = newest GROUP BY depart_date, return_date""", (origin, destination, since)):
            out[(dep, ret)] = (at, price, None)
        # SQLite：跟 MAX() 一起選的欄位取自最大值那一列
        for dep, ret, at, official in self.conn.execute(
                """SELECT depart_date, return_date, MAX(julianday(checked_at)), official FROM api_checks
                   WHERE origin=? AND destination=? AND parsed=1 AND julianday(checked_at) >= julianday(?)
                   GROUP BY depart_date, return_date""", (origin, destination, since)):
            seen = out.get((dep, ret))
            # 同一輪寫入的觀測和查價紀錄時間相同；查價紀錄比較新＝那次沒有可寫入的直飛價
            out[(dep, ret)] = ((at, None, official) if seen is None or at > seen[0] + 1e-6
                               else (seen[0], seen[1], official))
        return out

    def api_checked_for(self, provider: str, origin: str, destination: str,
                        depart_date: str, return_date: str, want: str, since: str) -> bool:
        """since 之後有沒有替這一組航空公司（want）查過這趟。"""
        return self.conn.execute(
            """SELECT 1 FROM api_check_wants
               WHERE provider=? AND origin=? AND destination=? AND depart_date=?
                 AND return_date=? AND want=? AND julianday(checked_at) >= julianday(?)""",
            (provider, origin, destination, depart_date, return_date, want, since)
        ).fetchone() is not None

    def record_calendar_hints(self, origin: str, destination: str,
                              rows: list[tuple[str, str, float]], fetched_at: str) -> None:
        """寫入一段 Picker 線索（去程日, 回程日, 價格）；同一趟只留最新的。順手清掉已出發的。"""
        self.conn.executemany(
            """INSERT INTO calendar_hints VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(origin, destination, depart_date, return_date)
               DO UPDATE SET price = excluded.price, fetched_at = excluded.fetched_at""",
            [(origin, destination, dep, ret, float(price), fetched_at) for dep, ret, price in rows])
        self.conn.execute("DELETE FROM calendar_hints WHERE depart_date < ?", (fetched_at[:10],))
        self.conn.commit()

    def calendar_hints(self, origin: str, destination: str, earliest: str,
                       since: str) -> list[tuple[str, str, float]]:
        """出發日 ≥ earliest、since 之後抓到的線索，價格由低到高。"""
        return [tuple(r) for r in self.conn.execute(
            """SELECT depart_date, return_date, price FROM calendar_hints
               WHERE origin=? AND destination=? AND depart_date >= ?
                 AND julianday(fetched_at) >= julianday(?)
               ORDER BY price, depart_date""", (origin, destination, earliest, since))]

    def record_kiwi_fares(self, origin: str, destination: str, first: str, last: str,
                          trips: list[tuple[str, str, float]], fetched_at: str) -> None:
        """出發日在 [first, last] 的 Kiwi 線索整批換成 trips（去程日, 回程日, 價格）；順手清掉已出發的。"""
        self.conn.execute("DELETE FROM kiwi_fares WHERE depart_date < ? OR (origin=? AND destination=?"
                          " AND depart_date BETWEEN ? AND ?)", (fetched_at[:10], origin, destination, first, last))
        self.conn.executemany("INSERT INTO kiwi_fares VALUES (?, ?, ?, ?, ?, ?)",
                              [(origin, destination, dep, ret, float(p), fetched_at) for dep, ret, p in trips])
        self.conn.commit()

    def kiwi_fares(self, origin: str, destination: str, earliest: str, since: str) -> list[tuple[str, str, float]]:
        """出發日 ≥ earliest、since 之後抓到的 Kiwi 線索 [(去程日, 回程日, 價格)]。"""
        return [tuple(r) for r in self.conn.execute(
            """SELECT depart_date, return_date, price FROM kiwi_fares
               WHERE origin=? AND destination=? AND depart_date >= ? AND julianday(fetched_at) >= julianday(?)
               ORDER BY depart_date, price""", (origin, destination, earliest, since))]

    def record_monitor_run(self, started_at: str) -> None:
        self.conn.execute("INSERT INTO monitor_runs (started_at) VALUES (?)", (started_at,))
        # 留 2 天：自我檢查要看「最近 2 輪」，跨過 UTC 午夜也還在
        keep_from = (datetime.fromisoformat(started_at) - timedelta(days=2)).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM monitor_runs WHERE julianday(started_at) < julianday(?)",
                          (keep_from,))
        self.conn.commit()

    def trip_watch_checked_since(self, origin: str, destination: str, depart: str, ret: str,
                                 since: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM trip_watch_checks WHERE origin=? AND destination=? AND depart_date=?"
            " AND return_date=? AND julianday(checked_at) >= julianday(?)",
            (origin, destination, depart, ret, since)).fetchone() is not None

    def record_trip_watch_check(self, origin: str, destination: str, depart: str, ret: str,
                                checked_at: str, price: float | None, carriers: str | None) -> None:
        self.conn.execute("INSERT INTO trip_watch_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (origin, destination, depart, ret, checked_at, price, carriers))
        self.conn.commit()

    def trip_watch_last_check(self, origin: str, destination: str, depart: str,
                              ret: str) -> tuple[float | None, str] | None:
        """最近一次成功查詢的 (價格（None＝查不到直飛）, 時間)；沒查過回 None。"""
        row = self.conn.execute(
            "SELECT price, checked_at FROM trip_watch_checks WHERE origin=? AND destination=?"
            " AND depart_date=? AND return_date=? ORDER BY julianday(checked_at) DESC, rowid DESC LIMIT 1",
            (origin, destination, depart, ret)).fetchone()
        return None if row is None else (row[0], row[1])

    def trip_watch_last_notified(self, origin: str, destination: str, depart: str,
                                 ret: str) -> tuple[float | None, str] | None:
        """(上次通知的價格（None＝通知的是查不到直飛）, 時間)；沒通知過回 None。"""
        row = self.conn.execute(
            "SELECT price, sent_at FROM trip_watch_notices WHERE origin=? AND destination=?"
            " AND depart_date=? AND return_date=?", (origin, destination, depart, ret)).fetchone()
        return None if row is None else (row[0], row[1])

    def record_trip_watch_notice(self, origin: str, destination: str, depart: str, ret: str,
                                 sent_at: str, price: float | None) -> None:
        self.conn.execute(
            "INSERT INTO trip_watch_notices VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(origin, destination, depart_date, return_date)"
            " DO UPDATE SET sent_at=excluded.sent_at, price=excluded.price",
            (origin, destination, depart, ret, sent_at, price))
        self.conn.commit()

    def exhaustion(self, provider: str) -> tuple[str, str] | None:
        """(第一次點數不足, 最近一次試還是不足)；沒有紀錄回 None。"""
        row = self.conn.execute("SELECT first_at, last_at FROM provider_exhaustion WHERE provider=?",
                                (provider,)).fetchone()
        return None if row is None else (row[0], row[1])

    def record_exhausted(self, provider: str, at: str) -> None:
        self.conn.execute(
            "INSERT INTO provider_exhaustion VALUES (?, ?, ?)"
            " ON CONFLICT(provider) DO UPDATE SET last_at=excluded.last_at", (provider, at, at))
        self.conn.commit()

    def clear_exhausted(self, provider: str) -> None:
        self.conn.execute("DELETE FROM provider_exhaustion WHERE provider=?", (provider,))
        self.conn.commit()

    def finish_monitor_run(self, started_at: str, *, google_requests: int) -> None:
        """這輪跑完時補上送出的 Google 實價查詢數（自我檢查判斷「沒送出查詢」用）。"""
        self.conn.execute("UPDATE monitor_runs SET google_requests=? WHERE started_at=?",
                          (int(google_requests), started_at))
        self.conn.commit()

    def note_notify_failure(self) -> None:
        """最新這輪多一則一個管道都沒送到的通知。沒有這輪的紀錄（測試直接呼叫）時不做事。"""
        self.conn.execute(
            "UPDATE monitor_runs SET notify_failures = notify_failures + 1"
            " WHERE rowid = (SELECT MAX(rowid) FROM monitor_runs)")
        self.conn.commit()

    def same_cache_price_since(self, offer, since: str) -> bool:
        """同一趟（航線、去回日、航空、艙等、來源）最新一筆快取價跟 offer 同價，而且在 since 之後
        寫入——是的話這筆不必再寫（2026-11-23：快取價 97% 是跟上一筆一模一樣的重抄）。"""
        row = self.conn.execute(
            """SELECT price, observed_at FROM observations
               WHERE origin=? AND destination=? AND depart_date=? AND return_date IS ?
                 AND carriers IS ? AND fare_class=? AND source=?
               ORDER BY julianday(observed_at) DESC, id DESC LIMIT 1""",
            (offer.origin, offer.destination, offer.depart_date, offer.return_date,
             offer.carriers, offer.fare_class, offer.source)).fetchone()
        if row is None or float(row[0]) != float(offer.price):
            return False
        return self.conn.execute("SELECT julianday(?) >= julianday(?)",
                                 (row[1], since)).fetchone()[0] == 1

    def digest_sent(self, day: str) -> bool:
        return self.conn.execute("SELECT 1 FROM digest_sends WHERE day=?", (day,)).fetchone() is not None

    def record_digest(self, day: str, sent_at: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO digest_sends VALUES (?, ?)", (day, sent_at))
        self.conn.commit()

    def tigerair_latest(self) -> dict:
        """每格最後記下的價格 {(出發地, 目的地, 日期): 價格}。"""
        out = {}
        for r in self.conn.execute(
                """SELECT origin, destination, depart_date, price FROM tigerair_fares
                   ORDER BY fetched_at, rowid"""):
            out[(r[0], r[1], r[2])] = r[3]
        return out

    def record_tigerair_fares(self, legs: dict, fetched_at: str, *, keep_from: str,
                              keep_to: str, history_since: str) -> int:
        """legs = {(出發地, 目的地, 日期): (價格, updatedAt)}；只寫新的格子和價格變了的。

        順手清理，讓表不會一直長：出發日不在 [keep_from, keep_to] 的整格刪掉；history_since
        之前寫的變化紀錄刪掉，但每格保留最新一筆（下次比對「有沒有變」要用）。回傳寫了幾筆。
        """
        last = self.tigerair_latest()
        rows = [(o, d, dep, float(price), up or None, fetched_at)
                for (o, d, dep), (price, up) in sorted(legs.items())
                if last.get((o, d, dep)) != float(price)]
        self.conn.executemany("INSERT INTO tigerair_fares VALUES (?, ?, ?, ?, ?, ?)", rows)
        self.conn.execute("DELETE FROM tigerair_fares WHERE depart_date < ? OR depart_date > ?",
                          (keep_from, keep_to))
        self.conn.execute(
            """DELETE FROM tigerair_fares
               WHERE julianday(fetched_at) < julianday(?)
                 AND rowid NOT IN (SELECT MAX(rowid) FROM tigerair_fares
                                   GROUP BY origin, destination, depart_date)""",
            (history_since,))
        self.conn.commit()
        return len(rows)

    def calendar_hints_fresh(self, origin: str, destination: str, start: str, end: str,
                             since: str) -> int:
        """出發日在 [start, end]、since 之後抓到的線索有幾筆（判斷這一段要不要重抓）。"""
        return self.conn.execute(
            """SELECT COUNT(*) FROM calendar_hints
               WHERE origin=? AND destination=? AND depart_date BETWEEN ? AND ?
                 AND julianday(fetched_at) >= julianday(?)""",
            (origin, destination, start, end, since)).fetchone()[0]

    def google_nonstop_trips(self, origin: str, destination: str,
                             since: str) -> list[tuple[str, str, float]]:
        """since 之後這條航線各行程最近一次的 Google 直飛實價時間（任何供應商），
        回傳 (depart_date, return_date, julianday)。"""
        return [tuple(r) for r in self.conn.execute(
            """SELECT depart_date, return_date, MAX(julianday(observed_at)) FROM observations
               WHERE origin=? AND destination=? AND source='google' AND stops=0
                 AND return_date IS NOT NULL AND return_date != ''
                 AND julianday(observed_at) >= julianday(?)
               GROUP BY depart_date, return_date""", (origin, destination, since))]

    def api_miss_trips(self, provider: str, origin: str, destination: str,
                       since: str) -> list[tuple[str, str, float]]:
        """since 之後這個供應商拿到頁面、看得出結果、卻沒有寫入任何觀測的行程，
        回傳 (depart_date, return_date, 最近一次的 julianday)。那一趟同時寫入的觀測（observed_at
        等於 checked_at）算有結果；失敗的頁面（parsed=0）看不出那天有沒有飛，不算。"""
        return [tuple(r) for r in self.conn.execute(
            """SELECT c.depart_date, c.return_date, MAX(julianday(c.checked_at)) FROM api_checks c
               WHERE c.provider=? AND c.origin=? AND c.destination=? AND c.parsed=1
                 AND julianday(c.checked_at) >= julianday(?)
                 AND NOT EXISTS (
                   SELECT 1 FROM observations o
                   WHERE o.provider=c.provider AND o.origin=c.origin
                     AND o.destination=c.destination AND o.depart_date=c.depart_date
                     AND o.return_date=c.return_date
                     AND julianday(o.observed_at) >= julianday(c.checked_at))
               GROUP BY c.depart_date, c.return_date""", (provider, origin, destination, since))]

    def prune_api_checks(self, provider: str, before: str) -> None:
        for table in ("api_checks", "api_check_wants"):
            self.conn.execute(f"DELETE FROM {table} WHERE provider=? "
                              "AND julianday(checked_at) < julianday(?)",
                              (provider, before))
        self.conn.commit()

    def record_cheap_day_notice(self, origin: str, destination: str,
                                depart_date: str, price: float,
                                notified_at: str) -> None:
        """記下「這個便宜日已經推播過」。每個(航線,出發日)只留最新一次——
        cheap_day_notify.should_notify 只需要「上次推的時間與價格」來決定
        要不要重推，保留完整歷史沒有讀者（long_range 的教訓）。"""
        self.conn.execute(
            """INSERT INTO cheap_day_notices VALUES (?,?,?,?,?)
               ON CONFLICT(origin, destination, depart_date) DO UPDATE SET
                 price=excluded.price, notified_at=excluded.notified_at""",
            (origin, destination, depart_date, price, notified_at))
        self.conn.commit()

    def record_insight(self, origin: str, destination: str, depart_date: str,
                       price_level: str, typical_low: float | None,
                       typical_high: float | None) -> None:
        """Google price_insights per route — latest wins (upsert)."""
        self.conn.execute("""CREATE TABLE IF NOT EXISTS route_insights (
            origin TEXT NOT NULL, destination TEXT NOT NULL,
            depart_date TEXT NOT NULL, price_level TEXT NOT NULL,
            typical_low REAL, typical_high REAL, updated_at TEXT NOT NULL,
            PRIMARY KEY (origin, destination))""")
        self.conn.execute(
            """INSERT INTO route_insights VALUES (?,?,?,?,?,?,datetime('now'))
               ON CONFLICT(origin, destination) DO UPDATE SET
                 depart_date=excluded.depart_date, price_level=excluded.price_level,
                 typical_low=excluded.typical_low, typical_high=excluded.typical_high,
                 updated_at=excluded.updated_at""",
            (origin, destination, depart_date, price_level, typical_low, typical_high))
        self.conn.commit()

    def record_alert(self, origin: str, destination: str,
                     depart_date: str, price: float, reason: str,
                     *, return_date: str | None = None,
                     carrier_signature: str | None = None,
                     price_source: str | None = None,
                     price_status: str | None = None,
                     reference_price: float | None = None,
                     reference_observed_at: str | None = None) -> None:
        """寫入 alert 事件。

        新增欄位皆為選填,呼叫端未提供時寫入 NULL,與歷史列語意一致。
        不保存 reference_carrier_signature——同航程比對要求兩側 carrier
        signature 相等,故它恆等於 carrier_signature 欄位,無稽核價值。
        """
        self.conn.execute(
            "INSERT INTO alerts (origin, destination, depart_date, price, reason,"
            " sent_at, return_date, carrier_signature, price_source, price_status,"
            " reference_price, reference_observed_at)"
            " VALUES (?,?,?,?,?,datetime('now'),?,?,?,?,?,?)",
            (origin, destination, depart_date, price, reason, return_date,
             carrier_signature, price_source, price_status, reference_price,
             reference_observed_at),
        )
        self.conn.commit()
