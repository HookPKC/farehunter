"""Export prices.db into docs/data.json for the web dashboard (GitHub Pages)."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

try:                                    # works both as script and as package module
    from farehunter.models import NEAR_TERM_DAYS, STAY_SQL
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from farehunter.models import NEAR_TERM_DAYS, STAY_SQL

try:
    from farehunter.current_price import resolve_current_price
except ImportError:                     # pragma: no cover
    from .current_price import resolve_current_price

try:
    from farehunter import health
except ImportError:                     # pragma: no cover
    from . import health

try:
    from farehunter import holidays as tw_holidays
except ImportError:  # pragma: no cover
    from . import holidays as tw_holidays
try:
    from farehunter import cheap_days
except ImportError:                     # pragma: no cover
    from . import cheap_days

try:
    from farehunter import archive
except ImportError:                     # pragma: no cover
    from . import archive


# 首頁「權威近期價格日曆」的單一真相來源(SSOT)。每個 depart_date 一格,
# 排序規則:14 天內的 fresh google 無條件優先,其次最新觀測。Hero 大字 =
# 本清單價格最低那格(前端 index.html reduce 同義)。FSC 的 Hero 驗證候選
# 必須呼叫本 helper,不得複製另一份 SQL,以免與首頁顯示漂移。
# 視窗與排序若要修改,改這裡一處即可,export 與 FSC 同步生效。
# 時間來源以 bind parameter 注入(見 authoritative_latest 的 as_of_*):
# 視窗規則逐字不變,只把 'now' 換成可注入的基準,讓測試能用固定時鐘。
_AUTHORITATIVE_LATEST_SQL = """WITH ranked AS (
                 SELECT depart_date, return_date, price, currency, carriers,
                        stops, observed_at, source,
                        ROW_NUMBER() OVER (
                          PARTITION BY depart_date
                          ORDER BY (source='google'
                                    AND observed_at >= datetime(?,'-14 days')) DESC,
                                   observed_at DESC, id DESC) AS rk
                 FROM observations
                 WHERE origin=? AND destination=? AND fare_class='any' AND stops=0
                   AND {stay}
                   AND depart_date >= date(?,'start of month','+1 month')
                   AND depart_date >= date(?,'+21 days')
                   AND depart_date <= date(?,'+{near_term_days} days'))
               SELECT depart_date, return_date, price, currency, carriers,
                      stops, observed_at, source
               FROM ranked WHERE rk=1
               ORDER BY depart_date LIMIT 100"""


# ---- Current-surface 專用查詢(Commit 3)------------------------------------
# 刻意與 _AUTHORITATIVE_LATEST_SQL 分開:那一份給 C″ planner 用,含「14 天內
# google 無條件優先」;current surface 不能讓 2–14 天前的 google 蓋掉剛觀測到
# 的快取價,所以這裡純粹依 observed_at 取最新,再由 current_price 純函式判定
# 狀態與 eligibility。兩份查詢共用同一組視窗條件,確保比較基礎一致。
_CURRENT_WINDOW = """WHERE origin=? AND destination=? AND fare_class='any' AND stops=0
                   AND {stay}
                   AND depart_date >= date('now','start of month','+1 month')
                   AND depart_date >= date('now','+21 days')
                   AND depart_date <= date('now','+{near_term_days} days')"""

_LATEST_ANY_SQL = """WITH ranked AS (
                 SELECT origin, destination, depart_date, return_date, price,
                        currency, carriers, stops, fare_class, observed_at, source,
                        ROW_NUMBER() OVER (PARTITION BY depart_date
                          ORDER BY observed_at DESC, id DESC) AS rk
                 FROM observations
                 {window})
               SELECT origin, destination, depart_date, return_date, price,
                      currency, carriers, stops, fare_class, observed_at, source
               FROM ranked WHERE rk=1 ORDER BY depart_date LIMIT 100"""

_LATEST_GOOGLE_SQL = """WITH ranked AS (
                 SELECT origin, destination, depart_date, return_date, price,
                        currency, carriers, stops, fare_class, observed_at, source,
                        ROW_NUMBER() OVER (PARTITION BY depart_date
                          ORDER BY observed_at DESC, id DESC) AS rk
                 FROM observations
                 {window} AND source='google')
               SELECT origin, destination, depart_date, return_date, price,
                      currency, carriers, stops, fare_class, observed_at, source
               FROM ranked WHERE rk=1 ORDER BY depart_date LIMIT 100"""


def latest_any(conn, o: str, d: str, near_term_days: int = NEAR_TERM_DAYS) -> list[dict]:
    """每個 depart_date 一筆最新觀測,不給任何來源優先權。"""
    sql = _LATEST_ANY_SQL.format(
        window=_CURRENT_WINDOW.format(near_term_days=near_term_days, stay=STAY_SQL))
    return [dict(r) for r in conn.execute(sql, (o, d))]


def latest_google(conn, o: str, d: str, near_term_days: int = NEAR_TERM_DAYS) -> list[dict]:
    """每個 depart_date 一筆最新 google 觀測(供衝突參考)。"""
    sql = _LATEST_GOOGLE_SQL.format(
        window=_CURRENT_WINDOW.format(near_term_days=near_term_days, stay=STAY_SQL))
    return [dict(r) for r in conn.execute(sql, (o, d))]


def _as_of_pair(as_of_date=None, as_of_ts=None) -> tuple[str, str]:
    """把可選的日期/時間基準正規化成 (ISO 日期, SQL 時間字串)。

    兩者皆為 None 時使用**真實 UTC 現在**,與 SQLite 的 date('now') /
    datetime('now') 語意完全一致(SQLite 的 'now' 就是 UTC)。刻意不使用
    date.today(),因為那是本機時區,在非 UTC 環境會與 SQL 差一天。

    只給 as_of_date(例如 planner 的 today)時,時間基準仍走真實 UTC 現在——
    這讓 production 的 14 天 google 優先窗行為逐字不變。
    """
    _utc = datetime.now(timezone.utc)
    if as_of_date is None:
        date_s = _utc.strftime("%Y-%m-%d")
    elif isinstance(as_of_date, str):
        date_s = as_of_date[:10]
    else:
        date_s = as_of_date.strftime("%Y-%m-%d")
    if as_of_ts is None:
        ts_s = _utc.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(as_of_ts, str):
        ts_s = as_of_ts
    else:
        ts_s = as_of_ts.strftime("%Y-%m-%d %H:%M:%S")
    return date_s, ts_s


def authoritative_latest(conn, o: str, d: str,
                         near_term_days: int = NEAR_TERM_DAYS,
                         as_of_date=None, as_of_ts=None) -> list[dict]:
    """回傳某航線近期價格日曆:每個 depart_date 一格權威價(dict list)。
    這是 Hero/chips 的單一真相來源;export 與 FSC 共用此函式。

    as_of_date / as_of_ts 為可注入的時間基準,沿用 planner 既有的
    (today, now_ref) 雙時間源慣例。兩者皆不傳時走真實 UTC 現在,
    production 行為與原本的 date('now') / datetime('now') 完全相同。
    """
    date_s, ts_s = _as_of_pair(as_of_date, as_of_ts)
    sql = _AUTHORITATIVE_LATEST_SQL.format(near_term_days=int(near_term_days), stay=STAY_SQL)
    return [dict(r) for r in conn.execute(sql, (ts_s, o, d, date_s, date_s, date_s))]


def hero_from_latest(latest: list[dict]) -> dict | None:
    """從權威日曆取 Hero 那一格:價格最低者。對應前端 index.html 的
    `latest.reduce((a,b)=>a.price<=b.price?a:b)`。空清單回 None。"""
    return min(latest, key=lambda x: x["price"]) if latest else None


def _route_insight(conn, o, d):
    try:
        row = conn.execute(
            """SELECT depart_date, price_level, typical_low, typical_high
               FROM route_insights WHERE origin=? AND destination=?
                 AND updated_at >= datetime('now','-14 days')""", (o, d)).fetchone()
        return dict(row) if row else None
    except Exception:
        return None      # 表尚未建立（快照還沒跑過）


def _health_route_list(config_path: str, observed: list[tuple[str, str]]
                       ) -> list[tuple[str, str]]:
    """健康檢查的航線清單:以 config.yaml 為真相,讀不到才退回已觀測航線。

    fail-open:export 是三個寫入 workflow（monitor／FSC／Verify）共用的最後一步,不能因為讀不到 config
    就整個掛掉。退回已觀測航線時健康報告仍然有效,只是抓不到「config 有列
    但從未成功抓過」的航線。
    """
    try:
        import yaml
        cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
        routes = [(r["origin"], r["destination"]) for r in cfg.get("routes", [])]
        if routes:
            return routes
    except Exception:                   # noqa: BLE001 — fail-open
        pass
    return observed


#: 連假清單往前看多遠（跟 monthly 一樣的出發日範圍）
HOLIDAY_HORIZON_DAYS = 330
#: 連假最低價優先採用這麼多天內的觀測（跟看板淡化舊價的 OLD_FADE_DAYS 同一條線）
HOLIDAY_FRESH_DAYS = 14


def _older_than(observed_at: str | None, now: datetime, days: int) -> bool:
    """觀測時間早於 now − days；時間讀不到時當作舊的。"""
    try:
        t = datetime.fromisoformat((observed_at or "").replace("Z", "+00:00"))
    except ValueError:
        return True
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return now - t > timedelta(days=days)


def build_holidays(conn, route_pairs, now: datetime, cal=None) -> dict:
    """看板的連假日曆：放假／補班日（前端算每格要請幾天假）＋接下來的連假與各航線那段期間的最低價。

    最低價的取法跟 monthly 相同：每個出發日取權威價（14 天內的 Google 實價優先，其餘取最新），
    只看直飛、晚數在範圍內的（models）；**至少重疊連假一半天數**（3 天連假要 2 天、7 天春節要 4 天）的行程裡取最便宜
    ——只碰到連假最後一天的行程不算「利用連假」。
    日曆檔讀不到時回空結構，前端就不顯示任何連假標籤。
    """
    cal = cal or tw_holidays.default()
    today = now.astimezone(timezone(timedelta(hours=8))).date()
    horizon = today + timedelta(days=HOLIDAY_HORIZON_DAYS)
    blocks = cal.blocks()
    upcoming = [b for b in blocks if b.end >= today and b.start <= horizon]
    out = {"years": sorted(cal.years),
           "off": sorted(d.isoformat() for d in cal.off),
           "workdays": sorted(d.isoformat() for d in cal.workdays),
           "upcoming": []}
    if not upcoming:
        return out
    per_route = {}
    for o, d in route_pairs:
        per_route[(o, d)] = [dict(r) for r in conn.execute(
            """WITH per_date AS (
                 SELECT depart_date, return_date, price, carriers, source, observed_at,
                        ROW_NUMBER() OVER (
                          PARTITION BY depart_date
                          ORDER BY (source='google'
                                    AND observed_at >= datetime('now','-14 days')) DESC,
                                   observed_at DESC, rowid DESC) AS rk
                 FROM observations
                 WHERE origin=? AND destination=? AND fare_class='any' AND stops=0
                   AND """ + STAY_SQL + """
                   AND return_date IS NOT NULL AND return_date != ''
                   AND depart_date BETWEEN ? AND ?)
               SELECT depart_date, return_date, price, carriers, source, observed_at
               FROM per_date WHERE rk=1""",
            (o, d, today.isoformat(), horizon.isoformat()))]
    for b in upcoming:
        routes = []
        for (o, d), rows in per_route.items():
            need = (b.days + 1) // 2
            hits = [r for r in rows if tw_holidays.overlap_days(
                r["depart_date"], r["return_date"], b) >= need]
            if not hits:
                continue
            # 新鮮（FRESH_DAYS 內觀測）的優先：幾十天前的快取價就算比較便宜，也不該排在今天的價格前面；
            # 整段連假都只有舊價時才用舊價（前端照樣標「N 天前」、淡化）
            best = min(hits, key=lambda r: (_older_than(r["observed_at"], now, HOLIDAY_FRESH_DAYS),
                                            r["price"]))
            routes.append({"origin": o, "destination": d, **best,
                           "leave_days": cal.leave_days(best["depart_date"], best["return_date"])})
        # 只有舊價的航線排後面，理由同上
        routes.sort(key=lambda r: (_older_than(r["observed_at"], now, HOLIDAY_FRESH_DAYS), r["price"]))
        out["upcoming"].append({**b.as_dict(), "routes": routes})
    return out


def build_usage(conn, now: datetime, quota_path: Path) -> dict:
    """各服務本月用了多少、還剩多少（看板的用量面板）。零 API：只讀 prices.db 與
    FSC 快照寫的 quota.json。任何一項讀不到就是 None，不猜數字。

    月份：Bright Data／Scrape.do 用 UTC 月（帳本與重置都是 UTC）；LINE 用台灣月份。
    """
    try:
        from farehunter import brightdata_flights as bd
    except ImportError:                 # pragma: no cover
        from . import brightdata_flights as bd
    try:
        from farehunter import chocodata_flights as cd, gflights2_flights as g2
        from farehunter import scrapingant_flights as sa, zenrows_flights as zr
    except ImportError:                 # pragma: no cover
        from . import chocodata_flights as cd, gflights2_flights as g2
        from . import scrapingant_flights as sa, zenrows_flights as zr
    month_utc = now.strftime("%Y-%m-01")
    out: dict = {"month": now.strftime("%Y-%m")}

    def _try(fn):
        try:
            return fn()
        except Exception as exc:        # noqa: BLE001 — 用量面板不得讓整份 export 失敗
            log.warning("用量面板某一項讀不到（%s）", exc)
            return None

    def _brightdata():
        r = conn.execute(
            "SELECT COALESCE(SUM(requests),0), COALESCE(SUM(ok),0), COALESCE(SUM(timeouts),0)"
            " FROM api_usage WHERE provider='brightdata' AND day >= ?", (month_utc,)).fetchone()
        return {"used": r[0], "ok": r[1], "timeouts": r[2], "limit": bd.MONTHLY_FREE,
                "target": int(bd.MONTHLY_FREE * bd.USE_FRACTION)}

    def _usage(provider, since):
        r = conn.execute(
            "SELECT COALESCE(SUM(requests),0), COALESCE(SUM(ok),0), MIN(day) FROM api_usage"
            " WHERE provider=? AND day >= ?", (provider, since)).fetchone()
        return r[0], r[1], r[2]

    def _chocodata():
        # 一次性還是每月重置不確定（chocodata_flights 的說明）：顯示近 30 天用量、累計，以及點數
        # 不足後的狀態。從沒用過就不顯示。
        total, _, first = _usage(cd.PROVIDER, "2000-01-01")
        if not total:
            return None
        since = (now.date() - timedelta(days=cd.WINDOW_DAYS - 1)).isoformat()
        used, ok, _ = _usage(cd.PROVIDER, since)
        try:
            row = conn.execute("SELECT first_at FROM provider_exhaustion WHERE provider=?",
                               (cd.PROVIDER,)).fetchone()
        except sqlite3.OperationalError:          # 還沒有這張表的舊檔
            row = None
        exhausted = row[0] if row else None
        gave_up = bool(exhausted) and (
            now - datetime.fromisoformat(exhausted)).total_seconds() >= cd.GIVE_UP_DAYS * 86400
        return {"used": used, "ok": ok, "limit": cd.WINDOW_MAX, "window_days": cd.WINDOW_DAYS,
                "today": _usage(cd.PROVIDER, now.strftime("%Y-%m-%d"))[0],
                "daily_max": cd.DAILY_MAX, "first_day": first, "total": total,
                "exhausted_since": exhausted, "gave_up": gave_up}

    def _gflights2():
        # 額度約 30 天重置、重置日不是月初：顯示近 30 天的用量。只在警報驗證不到時才用，
        # 常常是 0——0 也照實顯示（看得到「還沒用」才知道額度還在）。
        since = (now.date() - timedelta(days=g2.WINDOW_DAYS - 1)).isoformat()
        used, ok, _ = _usage(g2.PROVIDER, since)
        return {"used": used, "ok": ok, "limit": g2.WINDOW_MAX, "plan_limit": 150,
                "window_days": g2.WINDOW_DAYS,
                "today": _usage(g2.PROVIDER, now.strftime("%Y-%m-%d"))[0],
                "daily_max": g2.DAILY_MAX}

    def _scrapingant():
        # 每月重置（週期從註冊日起算，不是月初）：顯示近 30 天程式用掉的頁數。從沒用過就不顯示。
        since = (now.date() - timedelta(days=sa.WINDOW_DAYS - 1)).isoformat()
        used, ok, _ = _usage(sa.PROVIDER, since)
        if not used:
            return None
        return {"used": used, "ok": ok, "limit": sa.WINDOW_MAX, "window_days": sa.WINDOW_DAYS,
                "today": _usage(sa.PROVIDER, now.strftime("%Y-%m-%d"))[0]}

    def _zenrows():
        # 週期從註冊日起算（每月 24 日），跟 ScrapingAnt 一樣顯示近 30 天程式用掉的頁數。從沒用過就不顯示。
        since = (now.date() - timedelta(days=zr.WINDOW_DAYS - 1)).isoformat()
        used, ok, _ = _usage(zr.PROVIDER, since)
        if not used:
            return None
        return {"used": used, "ok": ok, "limit": zr.WINDOW_MAX, "window_days": zr.WINDOW_DAYS,
                "today": _usage(zr.PROVIDER, now.strftime("%Y-%m-%d"))[0]}

    def _scrapedo():
        n = conn.execute(
            "SELECT COUNT(*) FROM observations WHERE provider='scrapedo' AND observed_at >= ?",
            (month_utc,)).fetchone()[0]
        return {"ok": n, "credits_used": n * 10, "credits_limit": 1000} if n else None      # 2027-01-01 起只手動跑

    def _serpapi():
        if not quota_path.exists():
            return None                 # FSC 快照還沒跑過（或測試環境）：正常，不必警告
        q = json.loads(quota_path.read_text(encoding="utf-8"))
        return {"left": q["total_searches_left"], "limit": q["searches_per_month"],
                "next_reset": q.get("next_reset_estimate"), "checked_at": q.get("checked_at")}

    def _line():
        tw = timezone(timedelta(hours=8))
        t = now.astimezone(tw)
        month_start = t.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        day_start = t.replace(hour=0, minute=0, second=0, microsecond=0)
        iso = lambda d: d.astimezone(timezone.utc).isoformat(timespec="seconds")
        cnt = lambda mode, since: conn.execute(
            "SELECT COUNT(*) FROM line_sends WHERE mode=? AND julianday(sent_at) >= julianday(?)",
            (mode, iso(since))).fetchone()[0]
        # export 直接開檔、不經 Store 的 migration：舊檔還沒有 quota_left 欄時就不讀它
        has_left = "quota_left" in [r[1] for r in conn.execute("PRAGMA table_info(line_sends)")]
        last = conn.execute(
            "SELECT quota_left, sent_at FROM line_sends WHERE quota_left IS NOT NULL"
            " AND julianday(sent_at) >= julianday(?) ORDER BY julianday(sent_at) DESC LIMIT 1",
            (iso(month_start),)).fetchone() if has_left else None
        return {"broadcasts": cnt("broadcast", month_start), "owner_only": cnt("owner", month_start),
                "broadcasts_today": cnt("broadcast", day_start),
                "quota_left": last[0] if last else None, "quota_left_at": last[1] if last else None}

    out["brightdata"], out["scrapedo"] = _try(_brightdata), _try(_scrapedo)
    out["serpapi"], out["line"] = _try(_serpapi), _try(_line)
    out["chocodata"], out["gflights2"] = _try(_chocodata), _try(_gflights2)
    out["scrapingant"], out["zenrows"] = _try(_scrapingant), _try(_zenrows)
    return out


def export(db_path: str = "prices.db", out_path: str = "docs/data.json",
           now: datetime | None = None,
           config_path: str = "config.yaml") -> dict:
    _now = now or datetime.now(timezone.utc)   # 可注入,供測試固定時鐘
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # 全歷史（航線清單、統計、趨勢、總筆數）讀 observations_all＝現行＋封存；
    # 其餘查詢只看未來出發日或近期觀測，封存的列不在範圍內（見 archive.py）。
    # 刻意 fail-closed、不包 try/except：封存檔不完整時寧可整份 export 失敗，
    # 也不輸出少算歷史的統計（ADR 0002 決定 6）。
    archive.attach(conn)

    routes = []
    route_rows = conn.execute(
        "SELECT DISTINCT origin, destination FROM observations_all ORDER BY origin, destination"
    ).fetchall()

    for rr in route_rows:
        o, d = rr["origin"], rr["destination"]

        # stats over full history
        srow = conn.execute(
            "SELECT COUNT(*) n, MIN(price) mn, AVG(price) av FROM observations_all "
            "WHERE origin=? AND destination=? AND fare_class='any'", (o, d)).fetchone()
        prices = [r["price"] for r in conn.execute(
            "SELECT price FROM observations_all WHERE origin=? AND destination=? "
            "AND fare_class='any' ORDER BY price", (o, d))]
        mid = len(prices) // 2
        median = prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2

        # fare calendar chips: a genuine NEAR-TERM calendar. Same window + same
        # per-date dedup ordering as intelligence._SELECT (see NEAR_TERM_DAYS) so
        # Hero/Cheapest here == Recommended cheapest there, by construction. Far
        # months live in the monthly strip, not here.
        latest = authoritative_latest(conn, o, d,
                                      as_of_date=_now.date(), as_of_ts=_now)

        # google-sourced chips carry no airline; attach the aviasales
        # reference airline seen for the same departure date (approximate)
        route_common = conn.execute(
            """SELECT carriers FROM observations
               WHERE origin=? AND destination=? AND fare_class='any'
                 AND carriers != '' AND stops=0
                 AND observed_at >= datetime('now','-30 days')
               GROUP BY carriers ORDER BY COUNT(*) DESC LIMIT 1""",
            (o, d)).fetchone()
        for item in latest:
            if item.get("source") == "google" and not item.get("carriers"):
                ref = conn.execute(
                    """SELECT carriers FROM observations
                       WHERE origin=? AND destination=? AND fare_class='any'
                         AND carriers != ''
                         AND abs(julianday(depart_date) - julianday(?)) <= 3
                       ORDER BY abs(julianday(depart_date) - julianday(?)) ASC,
                                observed_at DESC, rowid DESC LIMIT 1""",
                    (o, d, item["depart_date"], item["depart_date"])).fetchone()
                if ref:
                    item["ref_carriers"] = ref["carriers"]
                elif route_common:
                    item["ref_carriers"] = route_common["carriers"]

        # full-service (華航/長榮等) cheapest per date, attached to the same calendar
        full = {r["depart_date"]: r for r in conn.execute(
            """SELECT depart_date, price, carriers, MAX(observed_at) AS observed_at
               FROM observations
               WHERE origin=? AND destination=? AND depart_date >= date('now')
                 AND fare_class='full'
                 AND observed_at >= datetime('now', '-7 days') AND """ + STAY_SQL + """
               GROUP BY depart_date""", (o, d))}
        # ↑ 只用 7 天內、晚數在範圍內的：原本沒有時間上限，幾個月前的傳統航空價也會掛在格子上
        for item in latest:
            f = full.get(item["depart_date"])
            if f:
                item["full_price"] = f["price"]
                item["full_carriers"] = f["carriers"]

        # 傳統航空目前最低：每一趟（去回日）取 7 天內最新的一筆，再挑最便宜的。原本是
        # 「7 天內出現過的最低價」，同一趟後來漲價了也照樣端出舊的低價。晚數照 models。
        fsc_latest = conn.execute(
            """WITH latest AS (
                 SELECT depart_date, return_date, price, carriers, observed_at,
                        ROW_NUMBER() OVER (PARTITION BY depart_date, return_date
                                           ORDER BY observed_at DESC, rowid DESC) AS rk
                 FROM observations
                 WHERE origin=? AND destination=? AND fare_class='full'
                   AND depart_date >= date('now')
                   AND observed_at >= datetime('now', '-7 days') AND """ + STAY_SQL + """)
               SELECT depart_date, return_date, price, carriers, observed_at
               FROM latest WHERE rk=1 ORDER BY price ASC LIMIT 1""", (o, d)).fetchone()

        # trend: daily minimum across all departure dates
        history = [dict(r) for r in conn.execute(
            """SELECT substr(observed_at, 1, 10) AS day, MIN(price) AS min_price
               FROM observations_all WHERE origin=? AND destination=? AND fare_class='any'
               GROUP BY day ORDER BY day""", (o, d))]

        # monthly low across the planning horizon. Two-stage so a stale cache low
        # can't beat a current real price: (1) per departure date, take the most
        # authoritative fare — a fresh (<=14d) google/verified real price wins over
        # cache regardless of being higher; (2) per month, take the cheapest date.
        monthly = [dict(r) for r in conn.execute(
            """WITH per_date AS (
                 SELECT depart_date, return_date, price, carriers, source, observed_at,
                        ROW_NUMBER() OVER (
                          PARTITION BY depart_date
                          ORDER BY (source='google'
                                    AND observed_at >= datetime('now','-14 days')) DESC,
                                   observed_at DESC, rowid DESC) AS rk
                 FROM observations
                 WHERE origin=? AND destination=? AND fare_class='any' AND stops=0
                   AND """ + STAY_SQL + """
                   AND depart_date BETWEEN date('now') AND date('now','+330 days')),
               best_date AS (SELECT * FROM per_date WHERE rk=1),
               per_month AS (
                 SELECT substr(depart_date, 1, 7) AS ym, depart_date, return_date,
                        price, carriers, source, observed_at,
                        ROW_NUMBER() OVER (PARTITION BY substr(depart_date, 1, 7)
                                           ORDER BY price ASC) AS mrk
                 FROM best_date)
               SELECT ym, depart_date, return_date, price, carriers, source, observed_at
               FROM per_month WHERE mrk=1 ORDER BY ym""", (o, d))]
        # observed_at 給前端標「N 天前」：沒有上限的視窗會端出幾個月前的價格（2026-11-10
        # 稽核：72 格裡 31 格超過 14 天），舊價不能看起來跟今天的一樣。

        routes.append({
            "origin": o, "destination": d,
            "stats": {"n": srow["n"], "min": srow["mn"],
                      "avg": round(srow["av"], 1) if srow["av"] else None,
                      "median": median},
            "latest": latest,
            "current": resolve_current_price(
                latest_any(conn, o, d), latest_google(conn, o, d),
                _now).to_dict(),
            "fsc_latest": dict(fsc_latest) if fsc_latest else None,
            "insight": _route_insight(conn, o, d),
            "monthly": monthly,
            "history": history,
        })

    # 看板的「最新警報」：
    # - 已出發的不列（2026-10-31 還列著 10-29、10-30 出發的）——出發日是當地日期，用台灣日期比；
    # - 同一行程（航線＋去回日）只留最新一筆（例：TPE→KIX 11/05 價格再跌又送一次）；
    #   去回日不同就是不同行程，照列（KHH→NRT 11/23 有三種回程日，靠天數分得出來）；
    # - 帶回程日與價格狀態：前端才寫得出「幾天來回」，也才能照全站規則把快取估價寫成「約」。
    today_tw = _now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    alerts = [dict(r) for r in conn.execute(
        """SELECT origin, destination, depart_date, return_date, price, reason, sent_at,
                  price_source, price_status
           FROM (SELECT *, ROW_NUMBER() OVER (
                          PARTITION BY origin, destination, depart_date,
                                       COALESCE(return_date, '')
                          ORDER BY sent_at DESC, rowid DESC) AS rk
                 FROM alerts WHERE depart_date >= ?)
           WHERE rk = 1 ORDER BY sent_at DESC LIMIT 20""", (today_tw,))]
    alerts_24h = conn.execute(
        "SELECT COUNT(*) c FROM alerts WHERE sent_at >= datetime('now','-24 hours')"
    ).fetchone()["c"]
    total_obs = conn.execute("SELECT COUNT(*) c FROM observations_all").fetchone()["c"]

    # 航線健康。放進 data.json 而非另開檔案:三個寫入 workflow（monitor／FSC／Verify）都只 git add
    # prices.db + docs/data.json（+ 各自的 report），新檔案不會被 commit,
    # 而本輪不授權改 workflow。附帶好處是每輪 commit 的 diff 都會顯示
    # 狀態變化,git log 本身就成為斷線時間軸。
    # build_health_safe 失敗時回 None,payload 就帶 health: null——刻意不塞
    # 「全部健康」的空殼,那會被讀成「沒有異常」（絕不 silent fallback）。
    health_block = health.build_health_safe(
        conn,
        _health_route_list(config_path,
                           [(rr["origin"], rr["destination"]) for rr in route_rows]),
        _now)
    # 「哪天特別便宜」——跨出發日的相對比較。與 alerts 回答的是不同問題：
    # alerts 是「該買了」（要打斷你），這裡是「哪天便宜」（你規劃時來查）。
    # 用最新價而非史上最低，見 cheap_days 的說明。
    try:
        cheap = cheap_days.build_cheap_days(
            conn, [(rr["origin"], rr["destination"]) for rr in route_rows],
            now=_now)
    except Exception as exc:  # noqa: BLE001 — 看板功能不得讓整份 export 失敗
        log.warning("cheap_days 計算失敗（%s），本次以空清單輸出", exc)
        cheap = []
    usage = build_usage(conn, _now, Path(out_path).parent / "quota.json")
    try:
        holiday_block = build_holidays(
            conn, [(rr["origin"], rr["destination"]) for rr in route_rows], _now)
    except Exception as exc:  # noqa: BLE001 — 看板功能不得讓整份 export 失敗
        log.warning("連假日曆計算失敗（%s），本次不輸出", exc)
        holiday_block = None
    conn.close()

    payload = {
        "generated_at": _now.isoformat(timespec="seconds"),
        "env": os.environ.get("DATA_SOURCE_LABEL", "aviasales"),
        "totals": {"observations": total_obs, "routes": len(routes),
                   "alerts_24h": alerts_24h},
        "health": health_block,
        "routes": routes,
        "alerts": alerts,
        "cheap_days": cheap,
        "usage": usage,
        "holidays": holiday_block,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload


if __name__ == "__main__":
    import sys
    db = sys.argv[1] if len(sys.argv) > 1 else "prices.db"
    out = sys.argv[2] if len(sys.argv) > 2 else "docs/data.json"
    p = export(db, out)
    print(f"exported {p['totals']['observations']} observations, "
          f"{p['totals']['routes']} routes -> {out}")
    _h = p["health"]
    if _h is None:
        print("route health: unavailable")
    else:
        print(f"route health: {_h['counts']}"
              + (f"  degraded: {', '.join(_h['degraded'])}" if _h["degraded"] else ""))
