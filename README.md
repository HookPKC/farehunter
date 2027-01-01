# FareHunter v1 — 台灣出發機票低價監控

自動監控指定航線票價，記錄歷史價格，偵測低價並透過 Telegram / LINE 通知。
資料來源為 **Travelpayouts / Aviasales Data API**（合法官方 API，非爬蟲）。
（v1 原使用 Amadeus Self-Service，因其於 2026-07-17 停止服務，v1.1 已切換資料源。）

## 架構

```
config.yaml ──> runner ──> Aviasales Data API ──> parse ──> SQLite (prices.db)
                                                        │
                                              analyzer（三條規則）
                                                        │
                                        Telegram / LINE 通知（含去重）
```

- `src/farehunter/travelpayouts.py` — Aviasales prices_for_dates 客戶端，含 429 重試
- `src/farehunter/storage.py` — SQLite 價格觀察與警報紀錄
- `src/farehunter/archive.py` — 出發日已過 30 天的觀測搬到 `archive/`，讓 `prices.db`
  不會撞到 GitHub 100 MiB 單檔上限（見 `docs/adr/0002-prices-db-archive.md`）
- `src/farehunter/analyzer.py` — 低價判斷規則
- `src/farehunter/notify.py`  — Telegram Bot API / LINE Messaging API push
- `src/farehunter/runner.py`  — 主流程與日期取樣
- `src/farehunter/fli_calendar.py` — 免費 Google 日曆實價（fli）的觀察程式；**觀察已結束、不採用**，
  workflow 2026-12-18 起停用。資料只在 `data/fli/`、不進 `prices.db`、不參與任何判斷
  （見 `docs/adr/0003-fli-google-calendar.md`）

## 低價判斷規則（任一觸發即通知）

| 規則 | 條件 | 何時可用 |
|---|---|---|
| `absolute` | 價格 ≤ 該航線設定的絕對門檻 | **第一天就可用** |
| `new_low` | 價格 < **整條航線**的歷史最低 | 航線累積 ≥ 20 筆觀察 |
| `big_drop` | 價格 ≤ **該出發日**中位數 × 65%，且 ≤ 門檻 × 1.25 | 該出發日累積 ≥ 20 筆觀察 |
| `seasonal` | 高於門檻，但在**同一段出發日**（前後 14 天）裡屬最便宜一成、比中位數低 12% 以上，且 ≤ 門檻 × 1.25 | 同期近 14 天查過 ≥ 10 趟 Google 實價；不足時改跟官網每天的票價比，要最便宜 5%、低 25% 以上 |

各規則的比較基準刻意不同，因為它們問的問題不同：

- **`new_low` 比整條航線** —— 「這條航線史上最便宜」是極值事件，罕見而明確。
  改用單日基準會退化成「這天又刷新自己的紀錄」，那在累積初期天天發生
  （實測 5 週從 3 次暴增到 147 次）。
- **`big_drop` 比該出發日** —— 「這天相對它自己平常的價格反常地便宜」必須用
  單日基準。同一條航線不同出發日的均價可差到數倍（實測 TPE→KIX 從 5,853 到
  45,862），用混算的中位數會把「這天本來就貴」誤判成「大跌」。
- **`seasonal` 比同一段出發日的平常價** —— 固定門檻照某一段時間的價格定，換季就過期（2026-12-19 起門檻類警報一則都
  沒有）。被判斷的都是巡檢查到的 Google 實價；平常價看兩邊：Google 查過的，和官網（虎航、捷星）每天的票價，比其中
  一邊便宜夠多就算（ADR 0006）。
- **`big_drop`、`seasonal` 都有上限（門檻 × 1.25）** —— 春節、連假的「平常價」本來就貴，
  比它便宜三成還是 1 萬 2 以上，不算好價。

### 直飛

這裡的直飛是**去程和回程都直飛**，每個價格來源都這樣限定（2026-12-25 起；之前抓 Google 頁面的幾家只看去程，
約 5–6% 的價格其實配轉機回程，見 ADR 0004 文末）。

### 停留天數

只通知、只推薦住 **3–7 晚**的來回行程（`models.MIN_STAY_NIGHTS`／`MAX_STAY_NIGHTS`）。
抓價時同一個出發日優先留範圍內最便宜的行程（30 晚的低價不會蓋掉 5 晚的），超出範圍的
只在沒有別的選擇時留著當歷史紀錄：不發警報、Bright Data 不巡檢、看板的價格格子／目前最低／
便宜日／每月最低與推薦都不列。歷史統計與走勢不受影響。

### 連假日曆

看板會在每個日期旁標「請假 N 天」（出發到回程之間的上班日數），碰到連假時加上「🎌春節」之類的標籤；
另有「接下來的連假」清單，列出各航線跟連假重疊至少一半天數的最便宜直飛來回（14 天內的價格優先）。
資料是 `data/tw_holidays.json`（人事行政總處辦公日曆表），每年更新一次，見 RUNBOOK §3g。
只影響看板，不影響價格判斷與通知。

### 巡檢先查哪些、多久重查

抓頁面的額度有限，花在最可能換到通知的行程上：虎航、捷星官網和 Kiwi 上看起來會低於通知門檻的日子，八條線一起先
查完，再查官網最便宜的和接近門檻的行程，最後補資料太少的日子。最近通知過的（含同一波便宜）不優先；同期低價在台灣半夜先不查，
等早上 7 點後。同一趟離通知門檻越近越常查（一天半到七天），官網一降價就馬上查；看板上每月最低的那一趟最多隔三天（ADR 0007）。

### 巡檢低價也發警報

巡檢（Bright Data、ScrapingAnt 等）以及 SerpAPI／Scrape.do 剛查到的 Google 直飛實價，低於門檻（`absolute`）
或是同期低價（`seasonal`）時，也會發「已驗證」警報——只限 `config.yaml` 裡開了 `sweep_alerts: true` 的航線
（目前八條線全開），住 3–7 晚，去重跟一般警報共用。

傳統航空（華航、長榮、星宇、國泰等）另有特價警報：比傳統航空同期平常價便宜 12% 以上、是最便宜的一成，而且最多比廉航
平常價貴 3,000（傳統航空多半含託運行李）才發；同一條線差不多時間出發的，14 天內只說一次。`config.yaml` 的
`defaults.full_alerts` 打開才會發（ADR 0006 文末）。

### 去重

同一個行程（航線＋去回程日＋航空公司＋價格狀態）在 **30 天內**只通知一次，
除非新價格比**已通知過的最低價**再便宜 10% 以上，或狀態升級為「已驗證」。

另外，**同一條線、同一個出發日**（不管回程哪天、哪家航空）**7 天內**只通知一次，除非再便宜 10% 以上
（2026-11-23；回程差一天的兩趟對收的人是同一個消息）。

出發日相差 14 天以內的算**同一波便宜**，7 天內也只通知一次，除非再便宜 5% 以上（2027-01-01）：降價常常好幾週的日子一起降，
每個出發日各發一則就洗版了（2026-12-30 桃園飛東京一天 13 則）。同一輪先發最便宜的，其他日期列在通知最後的「同價位的其他
日期」。只有「已驗證」的通知算說過，快取價不算。

這兩關都用最終價格、在發送前判斷；「史上最低」與「傳統航空特價」各自一桶，不跟一般低價互相擋。

`unverified` 與 `conflict` 視為同一個狀態桶——兩者的差別只在於當下有沒有一筆
落在 48 小時參考窗內的 Google 觀測，價格本身沒有變，不構成新消息。

已經用「已驗證」通知過的行程，之後驗證落空（Bright Data 逾時、只查到別家航空公司）
只能以未驗證／衝突發出時，也要比**已驗證的最低價**再便宜 10% 以上才發——降級不是新消息。
這一關在驗證之後才判斷：實價大跌而快取還沒跟上時，新低價照樣以「已驗證」發出。

## 安裝

```bash
pip install -r requirements.txt
pip install -r requirements-test.txt    # 要跑測試才需要
cp .env.example .env    # 填入金鑰後 export，或直接設定環境變數
```

套件版本是鎖死的（附雜湊），要更新就跑 `python scripts/update_requirements.py`，見 RUNBOOK §3h。

### 1. 取得 Travelpayouts Token（免費）

1. 到 https://www.travelpayouts.com 註冊（開放註冊，填 email 即可）
2. 登入後到個人資料（Profile）的 **API token** 區塊複製 token
3. 設定環境變數 `TRAVELPAYOUTS_TOKEN`

資料來自 Aviasales 使用者近期搜尋的快取低價，天生適合價格監控；
但不是即時報價，下訂前一律點警報裡的連結核對現價。

### 2. Telegram 通知（可選）

1. 跟 @BotFather 建立 bot，取得 `TELEGRAM_BOT_TOKEN`
2. 跟你的 bot 說一句話，然後開 `https://api.telegram.org/bot<TOKEN>/getUpdates` 找到 `chat.id` → `TELEGRAM_CHAT_ID`

設了 Telegram 之後，擁有者的通知都走 Telegram；LINE 只用來廣播給朋友（只發給擁有者的那一則，
Telegram 送到就不再用 LINE 發，保留額度也從 30 則降到 10 則）。每天早上的各線行情摘要（`daily_digest.py`）
2026-12-28 起關掉，`config.yaml` 的 `defaults.daily_digest` 改成 `true` 就會再發。細節見 RUNBOOK §3e。

### 3. LINE 通知（可選）

1. 到 https://developers.line.biz 建立 Messaging API channel
2. 取得 Channel access token → `LINE_CHANNEL_ACCESS_TOKEN`
3. 加你的官方帳號為好友，從 webhook 或 channel 設定頁取得你的 User ID → `LINE_USER_ID`

4. （選用）`LINE_BROADCAST=1`：改成廣播給官方帳號的所有好友。只廣播經 Google 驗證的警報，未驗證的只發給 `LINE_USER_ID`。免費額度有限，程式會配速：
   每天第一則一定廣播，同一天之後的只有額度夠用到月底時才廣播，否則只發給 `LINE_USER_ID`；
   台灣時間 23:00–07:00 靜音送達。詳見 `docs/RUNBOOK_HOOK.md` §3e。

兩個通知渠道都沒設定時，警報會直接印在終端機。

## 執行

```bash
python run.py                        # 用 config.yaml 與 prices.db
python run.py myconfig.yaml my.db    # 指定檔案

python -m pytest tests/ -v           # 跑測試（不需網路與金鑰）
```

## 免費雲端部署（GitHub Actions）

1. 把整個資料夾 push 到一個 **private** GitHub repo
2. Repo → Settings → Secrets and variables → Actions，新增 secret：
   `TRAVELPAYOUTS_TOKEN`，以及選用的
   `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`、`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_USER_ID`
3. Actions 頁面手動觸發一次 `FareHunter Monitor` 確認能跑
4. 之後**每小時**自動執行（GitHub schedule `:07` ＋ 外部觸發 `:17`；55 分鐘的
   防重複 guard 會跳過其中重複的那一次），`prices.db` 與 `docs/data.json`
   會自動 commit 回 repo。維運判斷見 `docs/HANDOFF_AI.md`：連續 ≥2 小時沒有
   新的 `chore: price observations` commit 才算異常
5. `Archive DB` 每天把出發日已過 30 天的觀測搬到 `archive/`（commit 訊息
   `chore: archive observations`）。漏跑幾天沒關係；這支 job 失敗也不影響每小時
   抓價。但 `archive/` 內容若與 `prices.db` 的帳本對不上，所有排程會故意停下來
   報錯，照 `docs/RUNBOOK_HOOK.md` §3b 還原

## 手機 App（GitHub Pages + PWA）

`docs/` 內含完整儀表板：出境看板風格、每航線價格趨勢圖、未來出發日票價日曆
（點日期直接開 Google Flights）、警報清單。每次監控執行後 `data.json` 自動更新。

啟用步驟：
1. Repo → Settings → Pages → Source 選 **Deploy from a branch**，
   Branch 選 `main`、資料夾選 **/docs** → Save
2. 開啟 `https://<你的帳號>.github.io/<repo名>/`
3. iPhone：Safari 分享 → **加入主畫面**。之後點圖示就是全螢幕 app，
   離線也能看最後一次的資料（service worker 快取）

注意：Pages 網址是公開的（repo 可以維持 private，Pages 需要付費方案才能設私有）。
內容只有票價資料，無金鑰無個資；介意的話可改用 Cloudflare Access 等方式擋。
首次執行前，儀表板會顯示標記為 SAMPLE 的示範資料。

## 調整監控航線

編輯 `config.yaml`。每條航線可覆寫 defaults，例如：

```yaml
  - origin: KHH
    destination: HND
    absolute_threshold: 8500
    non_stop: true
```

## 已知限制（v1.1 誠實聲明）

- **快取資料，非即時報價**：價格來自 Aviasales 使用者近期搜尋，熱門航線（TPE 出發）
  更新頻繁，冷門航線（KHH 出發）可能稀疏或缺資料——首跑後看 log 的
  `No cached fares` 訊息即可判斷。加 `market` 參數**沒有幫助**（2026-10 實測 12 個
  市場結果完全相同）；冷門線靠每小時的 Google 實價巡檢補（ADR 0004、0005）；
  評估過的 fli 不採用（ADR 0003）
- **看到的低價可能已失效**：快取價有時效，警報附訂票連結，下訂前務必核對
- **Google Flights 深連結帶「航線＋去回日期＋只要直飛」**：通知和看板的連結用結構化的 `tfs=` 參數（1 位成人、
  經濟艙；`google_links.py`，2026-12-25 起），點進去只列去回都直飛的航班，跟我們的實價同一種。票價隨時在變，
  無法保證落到同一筆票或同一價格。不要改回往 `q=` 疊加自然語言：曾附加 `for 1 adult economy class`，Google
  落地頁連目的地與日期都落空。
- **兩條統計規則的啟用時機差很多**：`new_low` 比整條航線，通常首日至數日內就會
  啟用（實測最薄的 KHH→NGO 也只花 2.6 天累積到 30 筆）。`big_drop` 比單一出發日，
  薄航線的多數出發日可能長期累積不到 30 筆而始終不觸發——實測 6 週後 KHH→CTS
  只有 8/73 個出發日達標、KHH→NGO 只有 4/33。這是刻意設計（見 `storage.py` 的
  `route_stats_by_date` docstring），不是故障
- **直接打開 `prices.db` 只看得到近幾個月**：出發日已過 30 天的觀測在
  `archive/` 裡。程式裡的全歷史統計（new_low、首頁統計與趨勢圖）照樣算全部；
  自己查詢時用 `archive.attach(conn)` 後查 `observations_all`（見 ADR 0002）
- 尚未涵蓋：飯店、Error Fare 交叉比價、價格預測——這些是 v2+ 範圍，
  等歷史資料累積起來才有意義

## 開發準則

改動本專案前請先讀 [`docs/PLAYBOOK_SHORT.md`](docs/PLAYBOOK_SHORT.md)（60 秒速讀）；完整準則見 [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md)，可複用的任務模板見 [`docs/PROMPT_TEMPLATES.md`](docs/PROMPT_TEMPLATES.md)。

維運與排程異常自救流程（非開發文件，供日常維護與無 AI 時使用）見 [`docs/RUNBOOK_HOOK.md`](docs/RUNBOOK_HOOK.md)。

AI 接手／交接時的通用開場指令（適用任何模型）見 [`docs/HANDOFF_AI.md`](docs/HANDOFF_AI.md)。
