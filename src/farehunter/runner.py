"""Runner: load config, iterate months per route, store, evaluate, notify."""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from .travelpayouts import (TravelpayoutsClient, parse_offers, TravelpayoutsError,
                            TRANSPORT_ERROR)
from .storage import Store, meaningfully_cheaper
from .analyzer import Verdict, evaluate
from .notify import TW, notify, channels_configured, LineBudget
from . import health
from . import price_state
from . import brightdata_flights as brightdata
from . import chocodata_flights as chocodata
from . import scrapingant_flights as scrapingant
from . import zenrows_flights as zenrows
from . import gflights2_flights as gflights2
from . import calendar_hints
from . import seasonal
from . import sweep_plan
from . import jetstar_calendar
from . import kiwi_fares
from . import official_fares
from . import other_dates
from . import tigerair_calendar
from . import daily_digest
from . import gap_fill
from . import trip_watch
from .models import MAX_STAY_NIGHTS, MIN_STAY_NIGHTS, Offer, stay_ok

log = logging.getLogger(__name__)


def _utc(stamp: str) -> datetime:
    """observed_at 字串 → 帶時區的時間；沒寫時區的一律當 UTC。"""
    ts = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _resolve_state(store, offer, now, authoritative=None):
    """把 Aviasales candidate 解析成價格狀態。本身零 API：只讀既有 observations。

    candidate 的 observed_at 即本輪抓取時刻（store.record 亦以此刻寫入），
    因此以 now 代表；reference 取同航程、不晚於 now 的最新 google 觀測。

    authoritative：同一輪剛向 Bright Data 查到的 Google 實價（Offer），直接當同輪權威價
    傳進去（price_state 原本就預留了這個參數），不靠 reference 從 DB 撈回來。
    """
    cand = _as_observation(offer, now)
    row = store.latest_itinerary_google(
        origin=offer.origin, destination=offer.destination,
        depart_date=offer.depart_date, return_date=offer.return_date,
        stops=offer.stops, fare_class=offer.fare_class,
        currency=offer.currency, not_after=now.isoformat(timespec="seconds"))
    ref = None
    if row is not None:
        ref = price_state.PriceObservation(
            origin=row["origin"], destination=row["destination"],
            depart_date=row["depart_date"], return_date=row["return_date"],
            price=row["price"], currency=row["currency"], carriers=row["carriers"],
            stops=row["stops"], fare_class=row["fare_class"],
            source=row["source"], observed_at=_utc(row["observed_at"]))
    auth = None if authoritative is None else _as_observation(authoritative, now)
    return price_state.resolve_alert_price(cand, now, reference=ref, authoritative=auth)


def _as_observation(offer, observed_at):
    return price_state.PriceObservation(
        origin=offer.origin, destination=offer.destination,
        depart_date=offer.depart_date, return_date=offer.return_date,
        price=offer.price, currency=offer.currency, carriers=offer.carriers,
        stops=offer.stops, fare_class=offer.fare_class,
        source=offer.source, observed_at=observed_at)


def _verify_with_brightdata(store, verifier, offer, now, judge, csig, current):
    """警報發出前用 Bright Data 驗證（ADR 0004）。回傳要發的 (pstate, eval_offer, verdict)，
    None＝這則不發。current 是驗證前的那一組。

    - 查到同航空公司的直飛價 → 同輪權威價、VERIFIED，再用實價重判：不便宜就不發
      （跟既有 VERIFIED 的語意一樣）。查不到、失敗或額度用完 → 照原本的狀態發，不漏發。
    - **24 小時內查過就不重查**：只有同一輪的實價才算 VERIFIED，所以一小時前查過的
      行程，驗證前的狀態又會回到 UNVERIFIED／CONFLICT、去重的桶子也不同——不擋的話，
      同一則警報（或實價不便宜的行程）每小時都會再花一次額度。改用那次的實價：
      不便宜、或已經用它通知過「已驗證」→ 不發；沒有同航空公司的直飛價 → 照原狀態發。
      「查過」只算**替同一組航空公司**查的那次：頁面只留全場最低與指定航空的價格，替樂桃
      查過的那次答不了亞航（2026-11-13 KHH-KIX：亞航 8,120 以未驗證發出，實價 10,910）。
      替別家查過的 → 重查一次。
    """
    o, d, dep, ret = offer.origin, offer.destination, offer.depart_date, offer.return_date
    recent = verifier.recent_match(o, d, dep, ret, offer.carriers)
    if recent is not None:
        recent_verdict = judge(replace(offer, price=recent.price))
        if not recent_verdict.is_deal:
            return None
        if store.recently_alerted(o, d, dep, recent.price, return_date=ret,
                                  carrier_signature=csig,
                                  price_status=price_state.VERIFIED,
                                  reference_price=None, reason=recent_verdict.reason):
            return None
        # 實價夠便宜、卻還沒通知過（例如上次送不出去）→ 重新驗證一次再發
    elif verifier.checked_recently(o, d, dep, ret, offer.carriers):
        return current
    auth = verifier.verify_alert(o, d, dep, ret, offer.carriers)
    if auth is None:
        return current
    pstate = _resolve_state(store, offer, now, authoritative=auth)
    eval_offer = (replace(offer, price=pstate.selected_price)
                  if pstate.state == price_state.VERIFIED else offer)
    verdict = judge(eval_offer)
    if not verdict.is_deal or _already_alerted(store, offer, pstate, verdict, csig):
        return None
    return pstate, eval_offer, verdict


def _drop_ceiling(route: dict) -> float | None:
    """big_drop 的價格上限＝固定門檻 × drop_max_ratio；沒設就不設上限（ADR 0006）。"""
    threshold, ratio = route.get("absolute_threshold"), route.get("drop_max_ratio")
    return threshold * ratio if threshold and ratio else None


def _already_alerted(store, offer, pstate, verdict, csig) -> bool:
    return store.recently_alerted(
        offer.origin, offer.destination, offer.depart_date, pstate.selected_price,
        return_date=offer.return_date, carrier_signature=csig,
        price_status=pstate.state, reference_price=pstate.reference_price,
        reason=verdict.reason)


def _same_departure_no_news(store, offer, pstate, verdict) -> bool:
    """同一條線、同一出發日 7 天內已通知過，這次沒有再便宜 10%（不管回程與航空：回程差一天的
    兩趟對收的人是同一個消息；2026-11-23 KHH-FUK 11/25 出發 6,781 發了兩次）。

    **只能用最終價格、放在發送前**：快取那條路驗證前就判斷，會拿快取價去比，實價大跌而快取還沒
    跟上時真正的新低價發不出去（同 _downgrade_without_news 的理由）。"""
    floor = store.departure_alert_floor(offer.origin, offer.destination, offer.depart_date,
                                        reason=verdict.reason)
    return floor is not None and not meaningfully_cheaper(pstate.selected_price, floor)


def _downgrade_without_news(store, offer, pstate, csig) -> bool:
    """這一趟已經用「已驗證」通知過，這次卻只能以未驗證／衝突發出（驗證落空：Bright Data
    逾時、只查到別家航空公司、或沒設金鑰），而且沒有比已驗證的最低價再便宜一截——不是新消息。
    比的是同一趟（航線、去回日、航空公司）30 天內已驗證的最低價，不分警報理由。

    去重原本是已驗證、未驗證各算一桶，所以這種降級會再發一次：2026-10-31～11-09 的 17 則有
    3 則（KHH-FUK 甚至比已驗證的貴：8,881 → 9,369）。**放在驗證之後、發送之前**：實價可能
    已經大跌而快取還沒跟上，在驗證前就擋，真正的新低價會永遠發不出去（PR #16 規格審查）。
    """
    if pstate.state == price_state.VERIFIED:
        return False
    floor = store.verified_alert_floor(
        offer.origin, offer.destination, offer.depart_date,
        return_date=offer.return_date, carrier_signature=csig)
    return floor is not None and not meaningfully_cheaper(pstate.selected_price, floor)


#: 巡檢供應商：它們寫入的是 Google 直飛實價（ADR 0004／0005）
SWEEP_PROVIDERS = (brightdata.PROVIDER, chocodata.PROVIDER, gflights2.PROVIDER,
                   scrapingant.PROVIDER, zenrows.PROVIDER)
SWEEP_ALERT_MIN_LEAD_DAYS = 2
#: 別的排程寫入的 Google 直飛實價：SerpAPI、Scrape.do（FSC Snapshot、Verify Airlines，每天各一次）。
#: 2026-12-23 前巡檢警報只看本輪上面那幾家，這兩家查到的低價一則都沒發：30 天漏 4 趟，例如
#: 12/22 查到 TPE-NRT 2027-02-16 出發 7,715（門檻 7,800）。現在由下一輪 monitor 一起判斷。
EXTERNAL_PROVIDERS = ("serpapi", "scrapedo")


def _sweep_alerts(store, cfg, now, line_budget, legs=None) -> int:
    """巡檢查到的直飛實價夠便宜就發警報（只限 config 開了 sweep_alerts 的航線）。

    警報原本只從 Aviasales 快取價觸發，Google 實價只拿來驗證；巡檢自己查到的低價只進資料庫
    和看板（2026-11-14：24 小時內有 19 趟低於門檻卻沒通知）。這些本身就是 Google 直飛實價，
    所以直接當「已驗證」：
    - 看兩條規則：固定門檻（absolute），以及高於門檻、但以同一段出發日來說便宜的同期低價
      （seasonal，ADR 0006）。big_drop／new_low 的基準是快取價算的統計，拿實價去比會誤判。
    - 同期低價每條線每天（台灣日期）最多 per_route_daily 則，同一輪有好幾趟時先發比同期便宜最多
      的；固定門檻不受這個上限影響。
    - 除了本輪巡檢，也看 EXTERNAL_PROVIDERS 在 CANDIDATE_SLA_HOURS 內寫入的（跟快取候選同一個
      「太舊不主動通知」標準），通知上的驗證時間寫它實際被查到的時間；上一輪看過的靠去重擋。
    - 住 MIN～MAX_STAY_NIGHTS 晚、出發日至少 SWEEP_ALERT_MIN_LEAD_DAYS 天後；同一趟取最新一次查到的最低價。
    - 去重跟快取那條路共用（同一趟、同航空 30 天內只發一次，除非再便宜 10%）。
    門檻是用快取價校準的：航線的門檻用實價重算過，才開 sweep_alerts（2026-11-16 先開 KHH-OKA）。
    """
    defaults = cfg.get("defaults", {})
    routes = {(r["origin"], r["destination"]): {**defaults, **r} for r in cfg["routes"]
              if r.get("sweep_alerts") and r.get("absolute_threshold")}
    if not routes:
        return 0
    stamp = now.isoformat(timespec="seconds")
    recent = (now - timedelta(hours=price_state.CANDIDATE_SLA_HOURS)).isoformat(timespec="seconds")
    earliest = (now.date() + timedelta(days=SWEEP_ALERT_MIN_LEAD_DAYS)).isoformat()
    rows = [(r, now) for r in store.google_rows_at(stamp, SWEEP_PROVIDERS)]
    rows += [(r, _utc(r["observed_at"]))
             for r in store.google_rows_between(recent, stamp, EXTERNAL_PROVIDERS)]
    best: dict = {}
    for r, seen_at in rows:
        key = (r["origin"], r["destination"])
        if key not in routes or r["depart_date"] < earliest:
            continue
        if not stay_ok(r["depart_date"], r["return_date"]):
            continue
        trip = (*key, r["depart_date"], r["return_date"])
        # 同一趟以最新一次查到的為準（別的排程查到的低價可能這一輪已經漲回去）；同一次查到好幾筆取最便宜
        if trip not in best or (seen_at, -r["price"]) > (best[trip][1], -best[trip][0]["price"]):
            best[trip] = (r, seen_at)

    sent_count = 0
    in_season = []
    for trip, (r, seen_at) in sorted(best.items(), key=lambda kv: kv[0]):
        route = routes[trip[:2]]
        threshold = route["absolute_threshold"]
        if r["price"] > threshold:
            hit = _seasonal_hit(store, route, trip, r, seen_at, legs)
            if hit is not None:
                in_season.append((*hit, trip, r, seen_at))
            continue
        verdict = Verdict(True, "absolute",
                          f"{r['price']:,.0f} {r['currency']} <= 門檻 {threshold:,.0f}")
        if _send_sweep_alert(store, trip, r, seen_at, now, verdict, line_budget, legs):
            log.info("巡檢警報：%s→%s %s~%s %s %.0f（門檻 %.0f）",
                     *trip, r["carriers"], r["price"], threshold)
            sent_count += 1

    midnight_tw = now.astimezone(TW).replace(hour=0, minute=0, second=0, microsecond=0)
    since_midnight = midnight_tw.astimezone(timezone.utc).isoformat(timespec="seconds")
    for ratio, verdict, daily_max, trip, r, seen_at in sorted(in_season, key=lambda h: h[0]):
        if store.alerts_by_reason_since(*trip[:2], seasonal.REASON, since_midnight) >= daily_max:
            continue
        if _send_sweep_alert(store, trip, r, seen_at, now, verdict, line_budget, legs):
            log.info("同期低價警報：%s→%s %s~%s %s %.0f（同期中位數的 %.0f%%）",
                     *trip, r["carriers"], r["price"], ratio * 100)
            sent_count += 1
    return sent_count


def _seasonal_hit(store, route: dict, trip: tuple, r, seen_at: datetime, legs=None):
    """高於固定門檻的實價是不是同期低價（ADR 0006）。是 → (價格／同期中位數, Verdict, 每天上限)；
    不是、沒開或同期資料不夠 → None。同期行情只用這一筆被查到之前的價格；查過的趟數不夠時用 legs
    （官網單程價，本輪抓的）估。"""
    rule = seasonal.rule_from(route)
    if rule is None:
        return None
    level = seasonal.level(store, route, trip[2], seen_at, rule, legs)
    if level is None or r["price"] > level.limit:
        return None
    ratio = r["price"] / level.median
    # 平常價＝中位數。原本寫「共比 35 趟」，使用者看不出是什麼、以為樣本變少了（2026-12-27）
    usual, among = ((f"約 {round(level.median, -2):,.0f}", "官網估價") if level.official
                    else (f" {level.median:,.0f}", " Google 實價"))
    verdict = Verdict(True, seasonal.REASON,
                      f"同期低價：{r['price']:,.0f} {r['currency']}，比前後 {rule.window_days} 天出發的平常價"
                      f"{usual} 便宜 {(1 - ratio) * 100:.0f}%（比過 {level.samples} 組不同日期的{among}）")
    return ratio, verdict, rule.per_route_daily


def _other_dates(store, legs, now: datetime, trip: tuple, price: float) -> list:
    """通知最後列的「同價位的其他日期」。只是加分項：算不出來就不列，通知照發。"""
    try:
        return other_dates.find(store, legs or {}, now, *trip, price)
    except Exception:
        log.exception("同價位的其他日期算不出來，通知照發: %s→%s %s", *trip[:3])
        return []


def _send_sweep_alert(store, trip: tuple, r, seen_at: datetime, now: datetime,
                      verdict: Verdict, line_budget, legs=None) -> bool:
    """發一則巡檢警報並記下；去重擋下、沒送出去都回 False。seen_at＝這個實價被查到的時間；
    legs＝本輪的官網單程價（列「同價位的其他日期」用）。"""
    o, d, dep, ret = trip
    offer = Offer(origin=o, destination=d, depart_date=dep, return_date=ret,
                  price=r["price"], currency=r["currency"], carriers=r["carriers"],
                  stops=0, duration="", fare_class="any", source="google",
                  provider=r["provider"])
    observed = _as_observation(offer, seen_at)
    pstate = price_state.resolve_alert_price(observed, now, authoritative=observed)
    if pstate.state != price_state.VERIFIED:
        return False                      # 沒有航空公司名稱等無法確認的情況；不確定就不發
    csig = price_state.carrier_signature(offer.carriers)
    if (_already_alerted(store, offer, pstate, verdict, csig)
            or _same_departure_no_news(store, offer, pstate, verdict)):
        return False
    sent = notify(offer, verdict, pstate, line_budget=line_budget,
                  others=_other_dates(store, legs, now, trip, offer.price))
    if not sent and channels_configured():
        log.error("巡檢警報發送失敗，下一輪巡檢查到時再發: %s→%s %s", o, d, dep)
        store.note_notify_failure()
        return False
    store.record_alert(o, d, dep, pstate.selected_price, verdict.reason,
                       return_date=ret, carrier_signature=csig,
                       price_source=pstate.selected_source, price_status=pstate.state,
                       reference_price=None, reference_observed_at=None)
    return True


#: 傳統航空特價警報（_full_alerts）：比這條線近 FULL_FLOOR_DAYS 天傳統航空的最低價再便宜
#: FULL_DROP_PCT% 才發；近期資料不到 FULL_MIN_HISTORY 筆的線不判斷。
FULL_FLOOR_DAYS = 14
FULL_DROP_PCT = 5.0
FULL_MIN_HISTORY = 30


def _full_alerts(store, cfg, now, line_budget) -> int:
    """傳統航空（非廉航）特價警報：這一輪巡檢查到的傳統航空 Google 直飛實價，比這條線近 14 天
    的最低價再便宜 5% 以上就發（2026-11-22 使用者決定；config 的 defaults.full_alerts 打開才發，
    預設關，12/1 LINE 額度重置後再開）。

    不用固定門檻：傳統航空的價格擠在很窄的區間（KHH-OKA 最便宜 6 個價位都在 9,002–9,074），又跟
    季節走，固定門檻差一點就從每月 2 則跳到 15 則以上。改成跟自己近 14 天的最低價比，門檻會自己跟著
    季節移動；只有真的降價（新的票價艙等）才響。11/16–11/22 回測 0 則（那週沒有特價）。
    其餘跟巡檢警報一樣：本身是 Google 實價、當「已驗證」；住 MIN～MAX_STAY_NIGHTS 晚、出發至少 2 天後；同一趟這輪
    只取最便宜的一筆；去重共用（同一趟、同航空 30 天一次，除非再便宜 10%）。
    """
    defaults = cfg.get("defaults", {})
    if not defaults.get("full_alerts"):
        return 0
    routes = {(r["origin"], r["destination"]) for r in cfg["routes"]}
    stamp = now.isoformat(timespec="seconds")
    since = (now - timedelta(days=FULL_FLOOR_DAYS)).isoformat(timespec="seconds")
    earliest = (now.date() + timedelta(days=SWEEP_ALERT_MIN_LEAD_DAYS)).isoformat()
    best: dict = {}
    for r in store.google_rows_at(stamp, SWEEP_PROVIDERS, fare_class="full"):
        key = (r["origin"], r["destination"])
        if key not in routes or r["depart_date"] < earliest:
            continue
        if not stay_ok(r["depart_date"], r["return_date"]):
            continue
        trip = (*key, r["depart_date"], r["return_date"])
        if trip not in best or r["price"] < best[trip]["price"]:
            best[trip] = r
    floors: dict = {}
    sent_count = 0
    for (o, d, dep, ret), r in sorted(best.items()):
        if (o, d) not in floors:
            floors[(o, d)] = store.full_floor(o, d, since, stamp, MIN_STAY_NIGHTS, MAX_STAY_NIGHTS)
        floor, n = floors[(o, d)]
        if floor is None or n < FULL_MIN_HISTORY:
            continue
        if r["price"] > floor * (1 - FULL_DROP_PCT / 100.0):
            continue
        offer = Offer(origin=o, destination=d, depart_date=dep, return_date=ret,
                      price=r["price"], currency=r["currency"], carriers=r["carriers"],
                      stops=0, duration="", fare_class="full", source="google",
                      provider=r["provider"])
        pstate = _resolve_state(store, offer, now, authoritative=offer)
        if pstate.state != price_state.VERIFIED:
            continue
        verdict = Verdict(True, "full_drop",
                          f"傳統航空 {r['price']:,.0f} {r['currency']} ≤ 近 {FULL_FLOOR_DAYS} 天最低 "
                          f"{floor:,.0f} 再低 {FULL_DROP_PCT:.0f}%")
        csig = price_state.carrier_signature(offer.carriers)
        if (_already_alerted(store, offer, pstate, verdict, csig)
                or _same_departure_no_news(store, offer, pstate, verdict)):
            continue
        sent = notify(offer, verdict, pstate, line_budget=line_budget)
        if not sent and channels_configured():
            log.error("傳統航空警報發送失敗，下一輪查到時再發: %s→%s %s", o, d, dep)
            store.note_notify_failure()
            continue
        store.record_alert(o, d, dep, pstate.selected_price, verdict.reason,
                           return_date=ret, carrier_signature=csig,
                           price_source=pstate.selected_source, price_status=pstate.state,
                           reference_price=None, reference_observed_at=None)
        log.info("傳統航空警報：%s→%s %s~%s %s %.0f（近 %d 天最低 %.0f）",
                 o, d, dep, ret, offer.carriers, r["price"], FULL_FLOOR_DAYS, floor)
        sent_count += 1
    return sent_count


# ---- 防重複 guard（fail-open）----------------------------------------------
# 目的：GitHub schedule、手動 Run、外部排程器（cron-job.org）任意組合觸發時，
# 若資料仍新鮮就跳過本輪，避免重複抓價與 commit 噪音。
# 鐵律：guard 只能「跳過」，絕不能「擋路」——任何讀取/解析錯誤一律照常執行，
# 寧可重複，不可讓 guard 自己成為新的停擺原因（PLAYBOOK 1-6 後續強化）。
#
# 時鐘來源：prices.db 裡 source='aviasales' 的最新觀測——只有這支 monitor 會寫。
# 原本讀的是 docs/data.json 的 generated_at，但那個欄位被全站共用：
# fsc-snapshot / verify-airlines / gcal-sweep / longrange-sweep 每次跑完都會執行
# 同一支 export_web 覆寫它。實測後果是每天固定漏抓 2 小時——
#   06:18 抓價 → 06:54 fsc snapshot 重置時鐘 → 07:xx 判定「資料才 23 分鐘新」跳過
#              → 07:24 airline verify 再重置 → 08:xx 又跳過 → 08:42 才恢復，
#   而 08:42 已偏離整點，於是 09:xx 再跳一次。
# 近三天 71 個整點中有 5 個完全沒有價格觀測，全部落在 07–09 UTC 這個區間。
GUARD_MINUTES = 55
#: 快取價沒變時最多隔這麼久重寫一筆（ADR 0002 2026-11-23）：保留「資料多新鮮」與各出發日的
#: 觀測筆數，同時去掉每小時重抄同價的 97%。健康檢查 24 小時沒資料才算 stale，6 小時不會誤報。
CACHE_REWRITE_HOURS = 6


def guard_decision(db_path: str = "prices.db",
                   force: bool | None = None) -> tuple[bool, float | None]:
    """回傳 (是否跳過, 資料齡分鐘)。資料齡不可知時回 (False, None)＝照常執行。

    force=None 時讀環境變數 FAREHUNTER_FORCE（'1'/'true' 視為強制執行）。
    """
    if force is None:
        force = os.environ.get("FAREHUNTER_FORCE", "").lower() not in ("", "0", "false")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            stamps = [conn.execute(
                "SELECT MAX(observed_at) FROM observations "
                "WHERE source='aviasales'").fetchone()[0]]
            try:   # 2026-11-23 起每輪開始時記一筆；舊資料庫沒有這張表就只看觀測
                stamps.append(conn.execute("SELECT MAX(started_at) FROM monitor_runs").fetchone()[0])
            except sqlite3.OperationalError:
                pass
        finally:
            conn.close()
        parsed = []
        for v in stamps:
            if v is None:
                continue
            ts = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            parsed.append(ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc))
        if not parsed:
            raise ValueError("尚無 aviasales 觀測")
        age = (datetime.now(timezone.utc) - max(parsed)).total_seconds() / 60
    except Exception as exc:  # noqa: BLE001 — fail-open：guard 絕不擋路
        log.warning("guard 無法判讀資料齡（%s），照常執行", exc)
        return False, None
    if force:
        return False, age
    return (0 <= age < GUARD_MINUTES), age


def _emit_skip_output() -> None:
    """寫入 GITHUB_OUTPUT 讓 workflow 後續步驟（export/commit）一併跳過。

    本地執行無 GITHUB_OUTPUT 時靜默略過。若不通知 workflow，export_web 會用
    「現在」重寫 generated_at——沒抓新價卻重置新鮮度時鐘，違反全站誠實語意。
    """
    out = os.environ.get("GITHUB_OUTPUT")
    if not out:
        return
    try:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("skip=true\n")
    except OSError as exc:
        log.warning("無法寫入 GITHUB_OUTPUT（%s）", exc)


def load_config(path: str = "config.yaml") -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not cfg or "routes" not in cfg:
        raise ValueError(f"{path} must define a 'routes' list")
    return cfg


def upcoming_months(n: int, today: date | None = None) -> list[str]:
    """Current month plus the next n-1 months, as YYYY-MM strings."""
    today = today or date.today()
    out = []
    y, m = today.year, today.month
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


# 連線層錯誤熔斷：同一輪累計這麼多次就不再呼叫 Travelpayouts，剩下的月份
# 直接計入 errors。每次逾時要等 60 秒，「掛著不回應」型故障下 80 次搜尋
# 會拖 80 分鐘——超過 monitor.yml 的 timeout-minutes: 30 照樣被砍，還一路
# 佔住 farehunter concurrency 群組，擋到 FSC / Verify 與下一小時。
# 刻意算累計而非連續：時好時壞的逾時一樣會累積到 job 上限。
# HTTP 錯誤（4xx/5xx）是秒回，不計入。
MAX_TRANSPORT_ERRORS = 3


def all_searches_failed(summary: dict) -> bool:
    """本輪有該搜的月份、卻沒有任何一次搜尋成功 → run.py 以 exit 1 結束。

    health.py「刻意不改 exit code」是怕擋到好資料的 commit；一次都沒成功時
    沒有資料可 commit，變紅反而讓心跳停、healthchecks 通知 Hook，也不會跑
    export 用「現在」重寫 generated_at。guard 跳過（searched=0）與薄航線
    回空（empty，不算 errors）都不算。
    """
    return summary["searched"] > 0 and summary["errors"] == summary["searched"]


def run(config_path: str = "config.yaml", db_path: str = "prices.db",
        now: datetime | None = None) -> dict:
    skip, age = guard_decision(db_path)
    if skip:
        log.info("資料齡 %.0f 分鐘 < %d 分鐘，跳過本輪（防重複 guard；"
                 "手動 Run 勾選 force 或設 FAREHUNTER_FORCE=1 可強制執行）",
                 age, GUARD_MINUTES)
        _emit_skip_output()
        return {"searched": 0, "recorded": 0, "alerts": 0, "errors": 0,
                "empty": 0, "zero_record_routes": [], "skipped": True}
    now = now or datetime.now(timezone.utc)   # production 不傳 → 真實時鐘
    cfg = load_config(config_path)
    defaults = cfg.get("defaults", {})
    client = TravelpayoutsClient()
    store = Store(db_path)
    line_budget = LineBudget(store, now)      # LINE 額度配速（見 notify.LineBudget）
    # empty / zero_record_routes 是零結果可觀測性的核心計數（見 health.py 的
    # 存在理由）：empty 數「API 成功但解析後零筆」的月份次數，
    # zero_record_routes 列出整輪一筆都沒寫進 DB 的航線。兩者都不是錯誤——
    # 薄航線偶爾回空是正常的——但必須可數、可見，否則一條航線可以連續 9 天
    # 全空而 workflow 從頭到尾綠燈。
    summary = {"searched": 0, "recorded": 0, "alerts": 0, "errors": 0,
               "empty": 0, "zero_record_routes": [], "unchanged": 0}
    run_started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.record_monitor_run(run_started)
    cache_since = (datetime.now(timezone.utc)
                   - timedelta(hours=CACHE_REWRITE_HOURS)).isoformat(timespec="seconds")
    # 日期基準一律由 now 導出，讓 run(now=) 是**完整**的時鐘注入。
    # 2026-09-06 生產事故：原本這裡與 upcoming_months() 各自取
    # date.today()（真實時鐘），但 run(now=) 只蓋到 _resolve_state 與
    # health。於是測試注入 RUN_NOW=2026-07-27、卻用寫死的出發日
    # 2026-09-05，等真實時間走到 09-06 那天出發日變成「昨天」被這行
    # 濾掉，測試轉紅——而 monitor.yml 先跑 pytest 才抓價，抓價停了 9 小時。
    # 半套的注入比完全不注入更危險：它讓人以為時鐘已經被控制住了。
    today_iso = now.date().isoformat()
    transport_errors = 0          # 見 MAX_TRANSPORT_ERRORS
    # Bright Data（ADR 0004）：沒有 BRIGHTDATA_API_KEY 就是 None，整輪跟以前完全一樣
    verifier = brightdata.Verifier(store, now) if brightdata.configured() else None
    # google-flights2（ADR 0005）：Bright Data 驗證不到時的第二驗證來源；沒有 RAPIDAPI_KEY 就是 None
    second = gflights2.Verifier(store, now) if gflights2.configured() else None
    sweep_candidates = []         # 本輪寫入的直飛來回快取價，抓完後給巡檢挑

    try:
        for route in cfg["routes"]:
            origin, dest = route["origin"], route["destination"]
            merged = {**defaults, **route}
            months = upcoming_months(merged.get("months_ahead", 6),
                                     today=now.date())
            # 兩組基準，都取自本輪寫入之前的狀態：
            #   route_stats     整條航線 → new_low（史上最低是極值事件）
            #   stats_by_date   單一出發日 → big_drop（反常便宜是相對事件）
            stats = store.route_stats(origin, dest)
            stats_by_date = store.route_stats_by_date(origin, dest)

            def judge(o, stats=stats, stats_by_date=stats_by_date, merged=merged):
                return evaluate(
                    o, stats,
                    date_stats=stats_by_date.get(o.depart_date),
                    absolute_threshold=merged.get("absolute_threshold"),
                    drop_pct=merged.get("drop_pct", 25.0),
                    min_history=merged.get("min_history", 30),
                    drop_max_price=_drop_ceiling(merged),
                )
            route_recorded = 0
            route_empty = 0

            for month in months:
                summary["searched"] += 1
                if transport_errors >= MAX_TRANSPORT_ERRORS:
                    summary["errors"] += 1
                    continue
                try:
                    payload = client.search_month(
                        origin, dest, month,
                        currency=merged.get("currency", "twd"),
                        market=merged.get("market"),
                        direct=merged.get("non_stop", False),
                        one_way=merged.get("one_way", False),
                    )
                except TravelpayoutsError as exc:
                    log.error("Search failed %s→%s %s: %s", origin, dest, month, exc)
                    summary["errors"] += 1
                    if exc.status_code == TRANSPORT_ERROR:
                        transport_errors += 1
                        if transport_errors == MAX_TRANSPORT_ERRORS:
                            log.error("連線層錯誤累計 %d 次，本輪停止呼叫 "
                                      "Travelpayouts，剩下的月份計入 errors",
                                      transport_errors)
                    continue

                offers = parse_offers(payload, origin, dest,
                    max_stops=0 if merged.get("non_stop") else None)
                if not offers:
                    log.info("No cached fares %s→%s %s", origin, dest, month)
                    summary["empty"] += 1
                    route_empty += 1
                    continue

                for offer in offers:
                    if offer.depart_date < today_iso:
                        continue                      # stale cache entry
                    # 沒變就不重寫（ADR 0002 2026-11-23）：同一趟同價、距上一筆不到 CACHE_REWRITE_HOURS
                    # 小時就跳過。計數照「看到幾筆」算，零記錄航線的判斷不受影響。
                    if store.same_cache_price_since(offer, cache_since):
                        summary["unchanged"] += 1
                    else:
                        store.record(offer)
                    summary["recorded"] += 1
                    route_recorded += 1
                    in_range = stay_ok(offer.depart_date, offer.return_date)
                    if offer.stops == 0 and offer.return_date and in_range:
                        sweep_candidates.append(offer)

                    # ---- evaluate 之前先解析價格狀態（零 API、只讀既有 DB）----
                    # 系統可能已有同航程的 Google 觀測；VERIFIED 時用權威價去
                    # 判定 deal，不符合就自然不產生 Alert（無 suppression）。
                    pstate = _resolve_state(store, offer, now)
                    eval_offer = offer
                    if pstate.state == price_state.VERIFIED:
                        eval_offer = replace(offer, price=pstate.selected_price)

                    verdict = judge(eval_offer)
                    if not pstate.eligible_for_alert:
                        continue          # candidate 過舊：不發主動通知
                    if not in_range:
                        continue          # 停留天數不在通知範圍（models.MIN/MAX_STAY_NIGHTS）
                    csig = price_state.carrier_signature(offer.carriers)
                    if not verdict.is_deal or _already_alerted(store, offer, pstate, verdict, csig):
                        continue
                    # 發 LINE 之前先用 Bright Data 查同一行程的 Google 實價（ADR 0004）。
                    # Bright Data 只寫直飛價，轉機的候選查了也對不上，所以不查。
                    if (verifier is not None and offer.return_date and offer.stops == 0
                            and pstate.state != price_state.VERIFIED):
                        checked = _verify_with_brightdata(
                            store, verifier, offer, now, judge, csig,
                            (pstate, eval_offer, verdict))
                        if checked is None:
                            continue
                        pstate, eval_offer, verdict = checked
                    # 還是沒驗證到（頁面上沒有那家航空、逾時、額度用完、沒設 Bright Data）→
                    # 再問 google-flights2 一次；流程與判斷跟上面完全相同。
                    if (second is not None and offer.return_date and offer.stops == 0
                            and pstate.state != price_state.VERIFIED):
                        checked = _verify_with_brightdata(
                            store, second, offer, now, judge, csig,
                            (pstate, eval_offer, verdict))
                        if checked is None:
                            continue
                        pstate, eval_offer, verdict = checked
                    if _downgrade_without_news(store, offer, pstate, csig):
                        continue
                    if _same_departure_no_news(store, offer, pstate, verdict):
                        continue
                    sent = notify(eval_offer, verdict, pstate, line_budget=line_budget)
                    if not sent and channels_configured():
                        log.error("通知發送失敗，保留至下一輪重試: %s→%s %s",
                                  origin, dest, offer.depart_date)
                        store.note_notify_failure()
                        continue
                    store.record_alert(
                        origin, dest, offer.depart_date,
                        pstate.selected_price, verdict.reason,
                        return_date=offer.return_date,
                        carrier_signature=csig,
                        price_source=pstate.selected_source,
                        price_status=pstate.state,
                        reference_price=pstate.reference_price,
                        reference_observed_at=(
                            pstate.reference_observed_at.isoformat(
                                timespec="seconds")
                            if pstate.reference_observed_at else None))
                    summary["alerts"] += 1

                time.sleep(merged.get("pause_seconds", 0.6))

            if route_recorded == 0:
                # 本輪這條航線一筆都沒寫進 DB。單次不代表故障（薄航線正常會
                # 有空輪），但必須被數到並升級成 warning——這是 KHH→NGO 能
                # 連續 9 天無人察覺的直接原因。
                summary["zero_record_routes"].append(
                    health.route_key(origin, dest))
                log.warning("航線本輪零記錄 %s→%s（%d/%d 個月回空）",
                            origin, dest, route_empty, len(months))

        # Picker 線索（ADR 0005，calendar_hints）：每輪最多抓一段 Google 日曆，告訴下面兩個巡檢先查
        # 哪幾天。線索價含轉機，只存在 calendar_hints；直飛實價仍然只由巡檢寫入。
        route_pairs = [(r["origin"], r["destination"]) for r in cfg["routes"]]
        hint_caps = {(r["origin"], r["destination"]): r["absolute_threshold"] * calendar_hints.CAP_RATIO
                     for r in cfg["routes"] if r.get("absolute_threshold")}
        if second is not None and not all_searches_failed(summary):
            try:
                summary["picker"] = gflights2.refresh_hints(store, now)
                log.info("google-flights2 Picker 本輪：%s", summary["picker"])
            except Exception:
                log.exception("Picker 線索更新意外失敗，本輪略過")

        # 官網票價（ADR 0005）：虎航每輪 2 個請求、捷星 8 個，都不用金鑰。兩家的單程價換成估計的含稅價
        # 合起來（official_fares），把「去回加總最便宜」的日子交給下面的巡檢先查。官網價不寫進價格資料
        # （虎航的另記在 tigerair_fares，收集中、不通知）；一家抓不到就只用另一家，都抓不到巡檢照舊。
        # Aviasales 全滅的輪次不 commit，所以不抓。
        tiger_legs, jet_legs, legs, official_hints = {}, {}, {}, {}
        if not all_searches_failed(summary):
            try:
                tiger_legs, summary["tigerair"] = tigerair_calendar.collect(store, now, route_pairs)
                log.info("虎航官網日曆本輪：%s", summary["tigerair"])
            except Exception:
                log.exception("虎航官網日曆意外失敗，本輪略過")
            try:
                jet_legs, summary["jetstar"] = jetstar_calendar.collect(route_pairs, now)
                log.info("捷星官網本輪：%s", summary["jetstar"])
            except Exception:
                log.exception("捷星官網意外失敗，本輪略過")
            try:
                legs = official_fares.estimate(tiger_legs, jet_legs)
                official_hints = official_fares.hints(
                    legs, route_pairs, now, hint_caps, limit=2 * official_fares.PER_ROUTE)
                log.info("官網線索：%s", {f"{o}-{d}": len(v) for (o, d), v in official_hints.items()})
            except Exception:
                log.exception("官網線索意外失敗，本輪略過")
            # Kiwi 公開查詢服務（ADR 0005，kiwi_fares）：每條線問一段出發日，補官網沒有的樂桃、酷航、泰獅航等。
            # 價格只存在 kiwi_fares、只決定先查哪幾天；抓不到就照舊。
            try:
                summary["kiwi"] = kiwi_fares.collect(store, now, route_pairs)
                log.info("Kiwi 本輪：%s", summary["kiwi"])
            except Exception:
                log.exception("Kiwi 線索意外失敗，本輪略過")
        # 多久重查、先查哪些（ADR 0007，sweep_plan）：各家巡檢共用一份，前一家查過的後一家就知道。
        plan = sweep_plan.SweepPlan(
            store, now, legs=legs,
            limits=sweep_plan.Limits(store, now, [{**defaults, **r} for r in cfg["routes"]], legs))
        if verifier is not None:
            verifier.hint_caps = hint_caps
            verifier.official_hints = official_hints
            verifier.plan = plan
            verifier.filler = gap_fill.GapPicker(store, now, route_pairs, rule=seasonal.rule_from(defaults),
                                                 legs=legs)

        if verifier is not None and all_searches_failed(summary):
            # Aviasales 全部失敗的輪次會 exit 1、不 commit prices.db，這輪的帳本會消失；
            # guard 也不會擋下一輪。這時巡檢等於花了額度卻不記帳，所以不巡檢。
            log.warning("Aviasales 本輪全部失敗，跳過 Bright Data 巡檢（帳本不會被 commit）")
            summary["brightdata"] = verifier.stats
        elif verifier is not None:
            # 抓完 Aviasales 後，剩下的 Bright Data 額度拿去查該查的行程，都查完就補同期資料最少的
            # 日子（ADR 0004、0007）。放在健康檢查之前，健康報告才看得到這輪補的資料。
            try:
                verifier.sweep(sweep_candidates, route_pairs)
            except Exception:
                # 巡檢是加分項：任何意外都不能讓整輪中止、跳過後面的匯出（HANDOFF §6 的
                # 10-18 事故就是一個沒接住的例外讓整輪停掉）
                log.exception("Bright Data 巡檢意外失敗，本輪略過")
            summary["brightdata"] = verifier.stats
            log.info("Bright Data 本輪：%s", verifier.stats)

        if second is not None:
            summary["gflights2"] = second.stats
            log.info("google-flights2 本輪：%s", second.stats)

        # ChocoData（ADR 0005）：一次性免費額度，只補冷門線。放在 Bright Data 巡檢之後，
        # 才不會重查它這輪剛查過的行程；Aviasales 全滅的輪次不 commit，帳本會消失，所以不跑。
        if chocodata.configured() and not all_searches_failed(summary):
            sweeper = chocodata.ColdSweeper(store, now)
            sweeper.hint_caps = hint_caps
            sweeper.official_hints = official_hints
            sweeper.plan = plan
            try:
                sweeper.sweep(sweep_candidates)
            except Exception:
                log.exception("ChocoData 巡檢意外失敗，本輪略過")
            summary["chocodata"] = sweeper.stats
            log.info("ChocoData 本輪：%s", sweeper.stats)

        # ScrapingAnt（ADR 0005）：每月重置的免費額度，同一套冷門線巡檢；放在 ChocoData 之後，
        # 兩家這輪查過的行程都會跳過。ChocoData 用完後由它接手。
        if scrapingant.configured() and not all_searches_failed(summary):
            try:
                ant = scrapingant.Sweeper(store, now)
                ant.hint_caps = hint_caps
                ant.official_hints = official_hints
                ant.plan = plan
                ant.sweep(sweep_candidates)
                summary["scrapingant"] = ant.stats
                log.info("ScrapingAnt 本輪：%s", ant.stats)
            except Exception:
                log.exception("ScrapingAnt 巡檢意外失敗，本輪略過")

        # ZenRows（ADR 0005、0006）：每月重置的免費額度，專補「同期查過最少」的出發日，讓同期低價判斷得了，
        # 八條線一起比。放在其他巡檢之後，它們這輪查到的都算進去。
        if zenrows.configured() and not all_searches_failed(summary):
            try:
                gaps = zenrows.GapSweeper(store, now, route_pairs, rule=seasonal.rule_from(defaults),
                                          legs=legs)
                gaps.plan = plan
                gaps.sweep()
                summary["zenrows"] = gaps.stats
                log.info("ZenRows 本輪：%s", gaps.stats)
            except Exception:
                log.exception("ZenRows 巡檢意外失敗，本輪略過")

        # 巡檢查到的直飛實價低於門檻 → 警報（只限 sweep_alerts 航線）。Aviasales 全滅的輪次
        # 不 commit，記下的警報會消失、下一輪重發，所以不跑。
        if not all_searches_failed(summary):
            try:
                n = _sweep_alerts(store, cfg, now, line_budget, legs)
                summary["sweep_alerts"] = n
                summary["alerts"] += n
            except Exception:
                log.exception("巡檢警報意外失敗，本輪略過")
            try:
                n = _full_alerts(store, cfg, now, line_budget)
                if n:
                    summary["full_alerts"] = n
                    summary["alerts"] += n
            except Exception:
                log.exception("傳統航空警報意外失敗，本輪略過")

        # 使用者指定行程的專屬追蹤（trip_watch）：每 12 小時查一次 Google 直飛實價，有變化就 Telegram。
        # 用 Bright Data，用量記進同一本帳。Aviasales 全滅的輪次不 commit，查過的紀錄會消失，所以不跑。
        if brightdata.configured() and trip_watch.trips(cfg) and not all_searches_failed(summary):
            try:
                summary["trip_watch"] = trip_watch.run(store, cfg, now)
            except Exception:
                log.exception("行程追蹤意外失敗，本輪略過")

        # Telegram 每日摘要（daily_digest）：台灣時間早上那輪發給擁有者，不用 LINE。放在所有警報
        # 之後，摘要才算得到這輪的實價與警報。Aviasales 全滅的輪次不 commit，「今天發過」的紀錄
        # 會消失、下一輪重發，所以不跑。
        if not all_searches_failed(summary):
            try:
                summary["digest"] = daily_digest.maybe_send(store, cfg["routes"], now,
                                                             trip_watch.trips(cfg))
                if summary["digest"].get("skipped") == "send_failed":
                    store.note_notify_failure()
            except Exception:
                log.exception("每日摘要意外失敗，本輪略過")

        if summary["zero_record_routes"]:
            # 只看 Aviasales：Bright Data 寫入的 Google 實價不算在內（冷門線常只有它）
            log.error("本輪 Aviasales 完全沒有資料的航線 %d/%d 條：%s",
                      len(summary["zero_record_routes"]), len(cfg["routes"]),
                      ", ".join(summary["zero_record_routes"]))

        # 自我檢查（health.self_check）判斷「這段時間有沒有送出 Google 實價查詢」用。
        # summary 的鍵跟 provider 同名（brightdata、gflights2、chocodata、scrapingant）。
        try:
            store.finish_monitor_run(run_started, google_requests=sum(
                int((summary.get(k) or {}).get("requests") or 0) for k in SWEEP_PROVIDERS))
        except Exception:
            log.exception("記錄本輪 Google 查詢數失敗，略過（只影響自我檢查的原因判斷）")

        # 累積視角：本輪零記錄只看當下，觀測齡才能抓到「已經斷線多天」。
        # 用 config 的航線清單而非 DB DISTINCT，否則從未成功抓過的航線
        # 永遠不會出現在健康報告裡。
        health_block = health.build_health_safe(
            store.conn,
            [(r["origin"], r["destination"]) for r in cfg["routes"]],
            now)
        health.log_health(health_block)
        summary["health"] = None if health_block is None else {
            "counts": health_block["counts"],
            "degraded": health_block["degraded"]}
    finally:
        store.close()

    log.info("Run summary: %s", summary)
    return summary
