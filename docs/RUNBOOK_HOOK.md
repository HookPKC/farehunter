# FareHunter RUNBOOK（Hook 專用・不需要 AI 也能照做）

這份文件的對象是**人類 Hook**。任何時候資料停更或看到警示，照這裡做即可。
（AI 接手時的開發規範在 `PLAYBOOK.md`，不在這份。）

---

## 0. 一分鐘總覽：出事時只需要三步

1. **看訊號**：收到 healthchecks email，或首頁出現黃/紅提示條。
2. **手動跑一次**：GitHub → repo → Actions → **FareHunter Monitor** → Run workflow → Run。
3. **看結果**：幾分鐘後首頁時間戳更新、提示條消失＝復原。若 **Deploy Pages** 變紅 → 點進去按 **Re-run all jobs**。

就這樣。以下是細節與設定卡。

---

## 1. 首頁提示條怎麼判讀

| 看到什麼 | 意思 | 要做什麼 |
|---|---|---|
| 沒有提示條 | 資料 90 分鐘內更新過，一切正常 | 不用做任何事 |
| **黃色**「資料已約 X 小時未更新」 | 錯過 1–2 輪更新，可能只是 GitHub 排程延遲 | 可先觀望一小時；急用就照第 2 節手動跑 |
| **紅色**「資料已超過 X 小時未更新」 | 排程很可能又停擺 | 照第 2 節手動跑；若一週內常發生，照第 4 節上外部排程 |
| 收到「All jobs were cancelled」email，或發現某一小時缺一筆更新 | 多半是正常現象：guard 跳過（別的來源剛更新過資料）、兩個排程排隊補跑、或 GitHub 平台偶發取消 | **單次 cancelled 且下一班正常更新＝忽略**。連續 **2 小時以上**首頁時間戳都不動，才照第 0 節處理。細節見 `HANDOFF_AI.md` §4 判讀表 |

提示條每 60 秒自動重算，頁面開著放久也準。

## 2. 手動執行 FareHunter Monitor（30 秒）

1. 開 `github.com/HookPKC/farehunter` → **Actions** 分頁
2. 左側點 **FareHunter Monitor** → 右側 **Run workflow**
3. `force` 選項**平常不用勾**。只有一種情況要勾：資料明明很新（55 分鐘內）
   但你就是要強制重抓——因為系統有「55 分鐘防重複 guard」，資料太新時
   會自動跳過以節省 API（run 會顯示成功但 log 寫「跳過本輪」，這是正常設計，
   不是壞掉）。
4. 按綠色 **Run workflow**，等 1–2 分鐘變綠勾。

## 3. Deploy Pages 失敗時（紅 ✗）

Pages 偶爾一次性抽風（歷史上發生過，artifact 都建好了最後一步掛掉，log 寫「No artifacts named
"github-pages"」）。2026-11-20 起 workflow 會自己等 30 秒再試一次，第二次也失敗才會變紅、寄信。
真的收到失敗信：多半下一輪（一小時內）就自己恢復；想馬上恢復就 Actions → **Deploy Pages** →
點進紅色那筆 → 右上 **Re-run all jobs**。重跑幾乎必過。

若紅的是 **FareHunter Monitor** 本身：點進 log 看第一個紅色步驟——若是「Run monitor」且最後一行是「✖ 本輪 N 次搜尋全部失敗」，往上看 `Search failed` 那幾行：提到 401/token，多半是 Travelpayouts token 過期，到 repo Settings → Secrets 更新 `TRAVELPAYOUTS_TOKEN`；提到 `API error 0: ReadTimeout`／`ConnectionError`，是 Travelpayouts 那端故障，不用處理，恢復後下一班自動補上（只有零星幾個月份逾時時 run 仍是綠的，不會紅）。若訊息是 `ArchiveIntegrityError`，照下面 §3b。

若紅的是 **FSC Snapshot**（或其 log 出現 401 / quota / Invalid API key）：到 SerpAPI dashboard 確認本月額度與 key 狀態（每日最多 6 次、月理論最多約 186 次，方案額度 250，見 dashboard），必要時產生新 key → repo Settings → Secrets 更新 `SERPAPI_KEY` → 舊 key 到 SerpAPI 端撤銷。key 一律不要貼進對話、文件或截圖。

**FSC 每日槽位（每日最多 6 次 SerpAPI）**：固定 3 個輪替槽（Rotation）＋ 最多 3 個實價驗證槽（Verification：Alert 最強低價警報／CTA 首頁推薦按鈕／Hero 首頁大字）。候選不足時驗證槽會少於 3、當天總查詢可能低於 6，屬正常，不是故障。看 log 末行「快照完成」那行的計數：`輪替 3/驗證 N`、`alert/cta/hero` 各幾槽、`API 成功/錯誤/成功無航班`。

**FSC 紅燈 vs 綠燈 warning 判讀**：
- 紅燈（run failed）：只有在「當天所有查詢都失敗」時才會發生（通常是 key 失效 401、額度用盡 quota、或網路問題）——照上一段換 key。**例外**：log 是 `ArchiveIntegrityError` → 跟 key 無關，照 §3b，不要換 key、不要重跑。
- 綠燈但 log 有 `API OK but no matching flight` warning：API 有成功、只是那天那條航線剛好沒有直飛航班可記錄——**這不是故障**，不需處理。

**手動重跑 FSC 注意**：每手動 dispatch 一次最多消耗 6 次額度。偶爾為之無妨（月餘裕約 64 次），但**避免連續多天手動重跑**，以免壓線。若擔心用量，到 SerpAPI dashboard 看當月累計即可。

## 3b. 封存檔出錯時（`ArchiveIntegrityError`）

背景：`prices.db` 只放近幾個月的觀測，出發日已過 30 天的舊資料每天由
**Archive DB** 搬到 `archive/` 資料夾（為了不撞到 GitHub 100 MiB 的單檔上限，
細節見 `docs/adr/0002-prices-db-archive.md`）。`prices.db` 裡記著每個封存檔
應該有幾筆；兩邊對不上時，程式會**故意停下來報錯**，而不是少算歷史資料去
亂發「史上最低」通知。

**怎麼認出來**：Monitor 紅燈，log 裡有 `ArchiveIntegrityError`，後面接
「封存檔 … 不見了」「封存檔 … 有 X 筆，manifest 記 Y 筆」或「封存檔 … 無法讀取」。

**影響範圍**：Monitor、FSC、Verify 一開始讀資料庫就停，**還沒打任何付費 API**
（不會白花額度），但這段期間沒有任何新價格進 repo、首頁時間戳不動。
healthchecks 約 3 小時後寄信；cron-job.org 不會寄（觸發本身是成功的）。
Deploy Pages 照常跑，只是重發沒變的舊資料。**當天處理**。

**絕對不要做**：重跑 Archive DB（它會報同一個錯，修不好）、刪掉 `archive/`
裡的檔案、手動改 `prices.db`、把程式改回「只讀 prices.db」（那樣不會報錯，
但「史上最低」會悄悄算錯，見 ADR 0002「已知限制」）。

**修法：把 `archive/` 還原成最後一次正常封存時的樣子**（約 5 分鐘）。需要：
bash 或 zsh（Windows 用 Git Bash）、能推送到本 repo 的 GitHub 登入（**不是**
cron-job.org 那顆只開 Actions 權限的 token）。git 2.23 以上直接照下面做；更舊
的 git（`git --version`）用下方的替代指令。

```bash
git clone --filter=blob:none https://github.com/HookPKC/farehunter
cd farehunter
# 最後一次正常封存的 commit（只有 Archive DB 會寫 archive/）
SHA=$(git log -1 --format=%H --grep='^chore: archive observations' -- archive/)
# 讓 archive/ 跟那個 commit 一模一樣（多出來的檔案也會一併移除）
git restore --source="$SHA" --staged --worktree -- archive/
git commit -m "fix: 還原封存檔（ArchiveIntegrityError）"
git push            # 被拒的話先 git pull --rebase 再 push
```

git 太舊、沒有 `git restore` 時，把那一行換成
`git rm -r -q --ignore-unmatch archive/ && git checkout "$SHA" -- archive/`（效果相同，已實測）。

然後照 §2 手動跑一次 **FareHunter Monitor**，變綠勾＝復原。若還是同一個錯，
把 log 的錯誤訊息整段交給 AI 處理（ADR 0002「維運」段落有完整說明）。

**若紅的是 Archive DB 本身**：不急，抓價不受影響，漏跑或紅幾天都沒關係。
- 錯誤是「搬移前後不一致…已 rollback」→ 什麼都沒被改動，隔天會自動重試；
  連續幾天都這樣再找 AI 看。
- 錯誤是「不見了」「manifest 記」或「無法讀取」→ 跟上面同一件事，照上面還原。
- 錯誤是「已存在但不在 manifest 裡」→ `archive/` 裡多了一個沒登記的檔案。
  通常是有人在自己電腦上跑封存跑到一半中斷留下的；**不要自己刪**，交給 AI
  確認裡面是否為空再處理（錯誤訊息裡有判斷方式）。
- 錯誤是 `too many attached databases` → 封存檔已經滿 10 個（ADR 0002 預估
  約 2–3 年後）。抓價不受影響，但 `prices.db` 會重新開始變大；找 AI 依
  ADR 0002「已知限制」提案。
- 紅在「Commit」且 log 有 `NON-FAST-FORWARD` → 封存期間有人（或合併 PR）
  另外推了 commit。沒有任何資料被改，隔天會自動重做。
- 紅在「Run tests」→ 跟 Monitor 的測試是同一套，Monitor 也會紅，照 §0 處理。

## 3c. fli Observe 紅燈時（觀察期 2026-10-26～12-18，**已停用**）

**2026-12-18 起已停用**（ADR 0003：四項標準全部 FAIL，Google 越來越常擋 GitHub 的 IP）。
不會再有紅燈或失敗通知信；程式、測試與 `data/fli/` 都保留。要重新啟用：Actions → fli Observe →
右上 ⋯ → **Enable workflow**。以下是啟用時的處理方式。

**先記住：這支壞了不影響任何東西。** 抓價、LINE 警報、首頁看板都不讀它的資料
（`data/fli/`），所以不用急。它是在試一個免費的 Google 實價來源（ADR 0003）。

紅的是 **observe** 這個 job 的最後一步（「Fail if the observation run failed」）時：
點進「Observe fli calendar + shadow comparison」，看**最後一行**那串 JSON 摘要：
- `"blocked"` 大於 0，或 `"stopped"` 開頭是 `blocked` → Google 擋了 GitHub 的 IP。
  偶發一次觀察就好；連續兩天都這樣，到 Actions → fli Observe → 右上 ⋯ →
  **Disable workflow** 停用，再找 AI。
- `"errors"` 幾乎都是 `google_error` 或 `fli`、而且 `"calendar_ok": 0` → Google 或 fli
  改版了。同樣先停用、再找 AI。
- `"problems"` 有 `shadow_targets` → 讀不到 prices.db；通常跟 Monitor 那邊的問題是同
  一件事，先照 §0 看 Monitor。
- 沒有摘要、log 停在半途 → 程式出錯或逾時；把 log 交給 AI。

其他紅法：
- 紅在「Install dependencies」→ fli 的套件裝不起來（例如被下架）。Monitor 不受影響，
  先停用、再找 AI。
- 紅在「Run tests」→ 跟 Monitor 同一套測試，Monitor 也會紅，照 §0 處理。
- **commit** 這個 job 紅在「Commit」且 log 有 `NON-FAST-FORWARD` → 跟別的寫入者撞到，
  **這一輪的紀錄就不要了**（下一輪照常），不用處理。

**看觀察結果**：Actions → fli Observe → 點最新一筆 → 頁面最下方「fli 觀察期報告」。
`criteria` 四項都是 PASS，就可以請 AI 提第二階段。日曆那項 FAIL 時看
`calendar_by_route`（每條航線「有價段數／計分段數」），就知道是哪條航線拖累；比價那項
FAIL 時看 `shadow_within_by_provider`／`calendar_vs_ref_by_provider`，分得出是 fli 不準
還是某個參考來源（SerpAPI／Scrape.do）本身有落差。

## 3d. Bright Data（Google 實價，2026-10-31 起）

**先記住：Bright Data 壞了不影響抓價和警報。** 它只是在每小時那一輪多查一些 Google
實價；查不到時警報照常發（標「未驗證」），看板照常更新。

- **看用量**：monitor 的 log 裡有一行「Bright Data 本輪：{…}」，`requests` 是這輪送出幾次、
  `errors` 是失敗幾次（其中 `timeouts` 是等不到回應的）、`recorded` 是寫進幾筆 Google 實價、
  `no_direct` 是頁面正常但那趟沒有去回都直飛的班次（或航空公司名稱對不上）、`ok_over_60s` 是等超過 60 秒才成功拿到
  結果的次數（2026-11-09 起等待上限放寬到 120 秒，這個數字大致就是放寬救回來的）。每月
  5,000 次免費、1 日重置，程式會自動配速用到約 4,750 次；用完就停，不會扣款。一輪花在
  Bright Data 上的時間到 10 分鐘就不再送新的請求（所以連續逾時的輪次，`requests` 會比
  `allowance` 少）。`alert_retries` 是警報發出前的驗證碰到解析不到的頁面、同一輪再查的次數
  （2026-12-13 起，含在 `requests` 裡），`sweep_retries` 是巡檢預估會通知的行程碰到時再查的次數（2026-12-28 起）。
  `why` 是這輪巡檢為什麼查這幾趟（2026-12-25 起，ADR 0007）。
- **同一趟多久重查一次**：離通知門檻越近越常查——10% 以內約一天半到三天、貴 10–25% 三天、更貴或沒有直飛七天；
  虎航、捷星官網降價 3% 以上馬上查；看板上每月最低的那一趟最多三天。都查完還有額度就補資料少的日子。
- **`errors` 連好幾輪都等於 `requests`**：多半是 Google 改版、解析不到，或金鑰失效。
  抓價不受影響，有空再找 AI 看。
- **log 有「page fetched but no itineraries parsed（… 標題「Verifying...」…）」**：Google 擋機器人的
  驗證頁。2026-12-11 起約三分之一的頁面是這種（之前約 15%），跟查哪一趟無關：巡檢多半就是少一筆；
  警報發出前的驗證、和預估會通知的行程碰到時，同一輪會再查一次，多半就拿到。括號裡的標題是
  「Before you continue…」是同意頁；標題正常、特徵有「有 aria-label」卻解析不到，才比較像
  Google 改版（要修 `brightdata_flights.parse`；若都是冷門線沒飛的日子，修 `no_flights`）。
- **log 有「Google 說沒有去回都直飛的班次」**：正常結果，那兩天就是沒有直飛（2026-12-25 起只抓去回都直飛）。
- **想停用**：到 GitHub repo → Settings → Secrets and variables → Actions，刪掉
  `BRIGHTDATA_API_KEY`。下一輪起就完全不碰 Bright Data。
- **安全**：Bright Data 後台或 API 給的 zone 密碼、金鑰，都不要貼進對話、文件或 commit。

## 3d-1. 巡檢低價警報（2026-11-16 起；目前八條線全開）

巡檢查到的 Google 直飛實價低於門檻，也會發「已驗證」警報。log 會出現「巡檢警報：KHH→OKA …」，
monitor 的 summary 有 `sweep_alerts`（這輪發了幾則）。SerpAPI（FSC Snapshot）1 小時內查到的也一起看
（2026-12-23 起；Scrape.do 也算，但 2027-01-01 起不再自動跑，見 §3d-5）。

- 只有 `config.yaml` 裡寫了 `sweep_alerts: true` 的航線會發。想關掉就刪掉那一行或改成 `false`。
- **同期低價**（2026-12-23 起，ADR 0006）：高於門檻、但比出發日前後兩週的行情明顯便宜，也會發。通知的
  觸發那行寫「同期低價：8,944 TWD，比前後 14 天出發的平常價 11,006 便宜 19%（比過 28 組不同日期的 Google
  實價）」，log 是「同期低價警報：…」。也跟官網（虎航、捷星）每天的票價比，標準更嚴；只有官網這邊算便宜時，通知寫
  「比…平常價約 13,600 便宜 37%（比過 175 組不同日期的官網估價）」。台灣時間 23:00–07:00 不主動去查這種
  （2026-12-28 起，ADR 0007 文末），所以多半早上 7 點後才收到；低於固定門檻的不受影響，隨時查、隨時發。設定在
  `config.yaml` 的 `defaults.seasonal`：
  - 覺得太多：把 `below_median` 從 0.88 降到 0.85（要再便宜一點才發）；
  - 覺得太貴：把 `max_ratio` 從 1.25 降低（大跌的上限是另一個設定 `defaults.drop_max_ratio`）；
  - 要關掉：`seasonal: false`。固定門檻不受影響。
- **同一波便宜 7 天只說一次**（2027-01-01 起，ADR 0006 文末；取代「同期低價每條線每天最多 1 則」）：同一條線、出發日相差
  14 天以內的算同一波，再便宜 5% 以上才會再說。覺得怎麼沒收到某一天：log 搜「差不多的說過了，不重複通知」，前幾天那則通知
  最後的「其他日期」多半就有它。要調就改 `storage.py` 的 `WAVE_AROUND_DAYS, WAVE_SUPPRESS_DAYS, WAVE_PCT`。
- **通知最後會列「同價位或更便宜的其他日期」**（2026-12-27 起，最多 4 個，便宜的在前）：同一條線、兩天內查過的
  Google 實價，或寫「約」的官網（虎航、捷星）估價。估價跟實價通常差 7% 以內、實價略高；想訂就把 Google 頁面的
  日期改成那天確認。沒有就不列。程式在 `other_dates.py`。
- **只看住 3–7 晚的行程**（2026-12-28 起，原本 2–10 晚）：通知、巡檢、每日摘要、看板都一樣。要改範圍就改
  `models.py` 的 `MIN_STAY_NIGHTS, MAX_STAY_NIGHTS`，一處改全部生效；`seasonal.Rule.official_min` 也要一起看
  （ADR 0006 文末）。
- 想多開一條線，先確認那條線的門檻是用實價重算過的，不然可能一次跳出好幾則。
- **傳統航空特價警報**（2026-12-10 起打開，2026-12-28 換規則）：華航、長榮、星宇、國泰等的直飛實價，三個條件都成立才發：
  比前後 14 天出發的傳統航空平常價便宜 12% 以上、是其中最便宜的一成、最多比廉航平常價貴 3,000。觸發那一行寫「傳統航空
  特價：13,381 TWD，比前後 14 天出發的傳統航空平常價 20,358 便宜 34%，比廉航平常價 11,581 貴 1,800（廉航多半不含託運
  行李）」，廉航那個寫「約」的是官網估價。log 是「傳統航空警報：…」。
  - 同一條線、前後 14 天出發的，14 天內只說一次，除非再便宜 5%；通知最後會列同價位的其他傳統航空日期。
  - 高雄飛札幌、名古屋沒有傳統航空直飛，不會有。
  - 覺得太貴：把 `full_fares.py` 的 `OVER_LCC` 從 3000 降低；要關掉：`config.yaml` 的 `defaults.full_alerts` 改 `false`。
  - LINE 照一般規則：同一條線 3 天內已經廣播過（不分廉航、傳統航空，除非這次再便宜 10%），這則只發 Telegram。

## 3d-2. ChocoData（冷門線的 Google 實價，2026-11-13 起）

**先記住：ChocoData 壞了或用完都不影響抓價、警報、看板。** 它只在每小時那一輪替四條冷門線
（KHH-CTS、KHH-NGO、KHH-FUK、KHH-OKA）多抓 1–2 頁 Google Flights，抓的是跟 Bright Data
同一個頁面、同一種價格。

- **額度是一次性的**：免費方案註冊時送 5,000 點、每頁扣 5，約 1,000 頁，**不會每月重置**。
  程式每天最多 30 頁、累計 950 頁就停，大約一個月用完。用完後 log 那行的 `allowance` 會是 0，
  這是正常的。
- **看用量**：monitor 的 log 有一行「ChocoData 本輪：{…}」，欄位意思跟 Bright Data 那行相同；
  `exhausted: true` 表示 ChocoData 回「點數不足」，本輪已停。後台（chocodata.com → Billing）
  的 Credit balance 是實際剩餘點數。
- **12/1 順便看一眼後台**：如果點數回到 5,000（其實每月重置），請 AI 把 `TOTAL_MAX` 調高即可。
- **想停用**：刪掉 repo secret `CHOCODATA_API_KEY`，下一輪起就完全不碰 ChocoData。
- **安全**：ChocoData 的金鑰是放在網址裡送出的，程式已經不印網址；金鑰一樣不要貼進對話、文件或 commit。

## 3d-2b. ScrapingAnt（冷門線的 Google 實價，2026-11-22 起，每月重置）

跟 ChocoData 同一套冷門線巡檢，價格跟 Bright Data 一樣是 Google 直飛實價。免費方案每月 10,000 點、
每頁 10 點（約 1,000 頁），週期從註冊日起算（這個帳號是每月 22 日）。ChocoData 約 12 月中用完後由它接手。

- **看用量**：monitor 的 log 有一行「ScrapingAnt 本輪：{…}」；看板最下面的用量面板有一列。程式每輪先查剩餘
  點數，把剩下的平均分到重置日，每輪最多 2 頁（每頁 6–20 秒）。
- **壞了不影響任何事**：只是少了這份實價。想停用就刪掉 repo secret `SCRAPINGANT_API_KEY`。

## 3d-2c. ZenRows（補同期資料的 Google 實價，2026-12-25 起，每月重置）

每小時最多查 1 頁（每天約 14 頁），專挑「同期查過最少」的出發日，讓同期低價（§3d-1）判斷得了；八條線都算。
查到的跟 Bright Data 一樣是 Google 直飛實價，夠便宜也會發警報。免費方案每月 5,000 點（一頁 10 點），
每月 24 日重置，沒綁信用卡，用完就停、不會扣錢。

- **看用量**：monitor 的 log 有一行「ZenRows 本輪：{…}」；看板最下面的用量面板有一列。`gap_days` 是未來
  120 天裡同期不到 10 趟的出發日數（八條線加總），剛接上時約 430，應該會慢慢變少。
- **出現 `REQS002`**：住宅 IP 沒開（程式一定會開，看到就是 ZenRows 改規定了）。`AUTH004`：點數用完，
  等 24 日重置。其他 `AUTH` 開頭的代碼或 HTTP 401：金鑰錯了，到 app.zenrows.com/settings/api-keys 重新
  複製，更新 repo secret `ZENROWS_API_KEY`。
- **安全**：金鑰放在網址裡送出，程式不印網址；金鑰一樣不要貼進對話、文件或 commit。
- **壞了不影響任何事**：只是少補一些資料。想停用就刪掉 repo secret `ZENROWS_API_KEY`。

## 3d-3. google-flights2（警報的第二驗證來源，2026-11-14 起）

Bright Data 驗證不到某一則警報時（頁面上沒有那家航空、逾時、額度用完），發出前會再用
google-flights2（RapidAPI，每月 150 次免費）查一次。查到同一家航空的直飛價就照實價判斷：夠便宜→
以「已驗證」廣播；不便宜→不發。查不到→照舊以「未驗證」只發給你。

- **看用量**：monitor 的 log 有一行「google-flights2 本輪：{…}」。驗證一則要查 2 次（去程、直飛回程），程式每天
  最多 10 次、30 天最多 130 次。
- **Picker 線索**（同一天起）：每週替 KHH-OKA／NGO／FUK 抓 Google 日曆的每日最低價，告訴巡檢先查哪
  幾天。這個價格含轉機，**只當線索**：不顯示、不發警報、不寫進價格資料；巡檢查到直飛實價才算數。
  log 那行是「google-flights2 Picker 本輪：{…}」，`skipped: fresh` 表示這週都抓過了、`quota` 表示
  額度要留給警報驗證（近 30 天 ≥ 90 次或當天 ≥ 3 次就不抓）、`failing` 表示上次失敗、隔 23 小時再試一次、
  `off` 表示被關掉。開關是 `calendar_hints.py` 的 `ENABLED`。**2026-12-24 起這個功能整個壞掉**（回「Something
  went wrong」，三條線都一樣，是 google-flights2 那邊的問題），恢復了會自動用回來，不用處理；巡檢現在主要靠
  官網線索和接近門檻的行程，不受影響。2026-12-14 曾因比較方法算錯被關掉、當天改回：線索日在名古屋命中率最高、沖繩很接近門檻，
  關掉的話名額會讓給幾乎查不到便宜票的固定日期（數字見 ADR 0005 文末）。
- **壞了不影響任何事**：只是少了第二次驗證。想停用就刪掉 repo secret `RAPIDAPI_KEY`。

## 3d-4. 官網票價：虎航、捷星（巡檢線索，虎航 2026-11-21、捷星 2026-12-25 起）

每輪 monitor 順便抓兩家官網的每日單程最低價，都不用金鑰：虎航 2 個請求（桃園、高雄，八條線都有），捷星 8 個
（KHH-NRT、KHH-OKA、TPE-NRT、TPE-KIX 去回各一個，約 11 秒）。這些是**單程價**，不是來回實價：不顯示、
不發警報、不寫進價格資料。

- **收集（只有虎航）**：價格有變才記一筆到 `tigerair_fares` 表，先收 1–2 週看特賣怎麼出現，再決定要不要做特賣提醒。
  目前**不發任何通知**。只記未來 120 天內出發的日子，變化紀錄只留 14 天，表約停在 3 MB 內。
- **巡檢線索**：兩家先換成估計的含稅價，同一天取便宜的那家，去回加總最便宜的日子由各家巡檢先去查 Google
  直飛實價；查到才算數。
- **看狀況**：monitor 的 log 有三行。「虎航官網日曆本輪：{…}」的 `ok: 2` 是兩個機場都抓到、`written` 是這輪記了
  幾筆變化；「捷星官網本輪：{…}」的 `ok: 8` 是全部抓到；「官網線索：{…}」是每條線挑了幾個日子。Bright Data
  那行的 `official_hinted` 是排了幾個官網線索。
- **壞了不影響任何事**：log 會出現「虎航官網日曆 TPE：HTTP 403」「捷星官網 KHH→NRT：HTTP 403」之類的警告，
  只是少了那一家的線索，巡檢照舊。一直壞的話（官網改版或擋掉），請 AI 看一下；要停用得改 `runner.py` 那一段。

## 3d-4b. Kiwi 公開查詢服務（巡檢線索，2026-12-28 起）

Kiwi.com 開放的機票查詢服務，免費、不用金鑰。每輪 monitor 每條線問兩次「這 30 天內出發、去回都直飛、住 3–7 晚，
最便宜的是哪幾天」（共 16 個請求，約 20 秒），兩小時輪完未來四個月。它查得到官網線索沒有的樂桃、酷航、泰獅航、亞航。

- **只當線索**：Kiwi 的價格不是 Google 的價格（通常比 Google 貴一點），不顯示、不發警報、不寫進價格資料。換算後
  快到通知門檻、而且現在發得出通知的日子，巡檢會排在最前面去查 Google 直飛實價；查到才算數。
- **看狀況**：log 有「Kiwi 本輪：{…}」，`ok: 16` 是全部問到；`skipped: failing` 是上次整輪失敗、三小時後再試。每查一個
  線索會有一行「線索（Kiwi）TPE→NRT 02-17~02-24：預估 7,819，Google 7,719」，看得出準不準；Bright Data 那行的
  `why` 裡 `Kiwi` 是這輪查了幾個。
- **`empty` 是回空清單的次數**：問太快時 Kiwi 不報錯、只回空的（12/28 三個同時問，80 次有 42 次是空的；一個接一個
  問 56 次都正常），跟真的沒班次分不出來，所以舊線索會留著。平常應該是 0；一直不是 0 就是問太快或那幾個月還沒開賣。
- **壞了不影響任何事**：只是少了線索，照官網和接近門檻的行程查。它沒公布使用上限，參數名稱也改過；出現「…筆行程都
  不符合條件（參數可能又改名了）」就是又改了，要改 `kiwi_fares.fetch`。

## 3d-5. 便宜日驗證（Verify Airlines，2027-01-01 起停止每天自動跑）

**為什麼停**：2026-12 一個月查到 32 筆，沒有一筆換到通知；Scrape.do 又常整天回 502、寄失敗信。看板「特別便宜」的日子現在
由每小時巡檢查實價，便宜的會走同期低價通知（§3d-1）；它附帶的便宜日推播最後一次是 12/18。

**想再用**：GitHub → Actions → Verify Airlines → Run workflow 手動跑一次；要恢復每天跑，就把 `verify-airlines.yml` 的
`schedule` 加回去（原本是 `cron: "0 7 * * *"`）。跑的時候用 Scrape.do 查看板上「特別便宜」的日子（最多 3 趟）的 Google 實價，
再更新看板、推播已驗證的便宜日。

- **Scrape.do 偶爾會整段時間回 HTTP 502**（失敗的不扣點數）。2026-12-26 起同一趟最多試 3 次；還是失敗就算了，
  看板更新和便宜日推播照做（用其他來源查到的實價）。原本失敗一次就整個中止、寄失敗信。
- **變紅、收到失敗信**＝連續 3 天全部失敗，或程式出錯。看「Verify board cheap days…」那步的 log：
  - 502 或逾時：Scrape.do 那邊的問題，等它恢復就好。價格警報和每小時巡檢不靠它，不受影響。
  - 401 或點數用完：免費方案每月 1,000 點，看 §3f 的用量；金鑰失效就到 Scrape.do 後台重拿，貼到 repo 的
    secret `SCRAPEDO_KEY`。
- 哪幾天全部失敗記在 `docs/verify-report.json` 的 `failed_days`，查到一趟就清空；同一天手動多跑幾次只算一天。

## 3e. LINE 通知發給誰、什麼時候響（2026-11-10 起）

**先記住：你永遠收得到每一則。** 朋友收到幾則，由 LINE 免費額度決定。

- **你的通知走 Telegram**（2026-11-21 起，bot：@Flightpkbot）：每則警報與便宜日推播都先發
  Telegram。原本 LINE「只發給你」的那一則，Telegram 送到了就不再用 LINE 發——LINE 每則扣 1 則
  額度，省下來給朋友的廣播。Telegram 送不出去時自動退回 LINE 發給你，不會漏。log 會出現
  「擁有者已經從 Telegram 收到這則，不再用 LINE 發」。要停用 Telegram：刪掉 repo secret
  `TELEGRAM_BOT_TOKEN`，一切回到只用 LINE。
- **每日行情摘要**（2026-11-21 起，只走 Telegram；**2026-12-28 起關掉**，使用者很少看。想打開：`config.yaml` 的
  `defaults.daily_digest` 改成 `true`）：每天台灣時間早上 8 點那輪，發一則各線近 4 天
  的最低 Google 直飛實價（住 3–7 晚，同一趟用最近一次查到的）、跟上週比漲跌、低於門檻的標 ✅，另列昨天警報數與 LINE 剩餘。
  那輪沒送成會在下一輪補，最晚到中午；一天只發一次（prices.db 的 `digest_sends`）。只列 Google 實價，
  不列快取估價與虎航官網價。log 會出現「每日摘要已發到 Telegram」。
  2026-11-22 起另列「傳統航空最低」（華航、長榮、星宇等的直飛實價，沒有傳統航空直飛的 CTS／NGO 不列）。
  2026-12-01 起每一趟行程追蹤（`watch_trips`）多一行（要追蹤行程、又想每天看到狀態，就把摘要打開）「🔎 追蹤中：…」：最近一次查到的價格、查詢時間、
  跟上次通知比（價格沒變時追蹤不發通知，看這行就知道有在跑）；超過 26 小時沒有新結果會標 ⚠️。

- **廣播與額度**：`LINE_BROADCAST=1` 時，通知會廣播給官方帳號的所有好友。每位收件人算一則；
  免費方案每月約 200 則，5 個人時一次廣播就用掉 5 則。
- **朋友只收驗證過的**（2026-11-14 起）：只有經 Google 驗證的警報才廣播；「疑似低價・未驗證」和
  「價格有落差」的只發給你。11/1–11/13 的 10 則未驗證警報有 3 則事後看是錯的，朋友收到錯價會
  不再相信警報。log 會出現「這則警報沒有經 Google 驗證，只發給擁有者、不廣播」。
- **額度**：已驗證的警報只要廣播完還留得下保留額度就廣播（2026-11-27 起不再替「月底前每天一則」預留：
  11/26 名古屋 6,910、比門檻低 10%，因為當天已廣播過一次、月底額度少而沒發給朋友；沒有好價的日子，
  預留的額度到月底就作廢）。浪費由下面「同一條線 3 天只廣播一次」擋掉。
  - 本月剩不到保留額度時，一律只發給你：有設 Telegram 時保留 3 則（只當 Telegram 壞掉時的備援；
    2026-11-26 由 10 降到 3），沒設時保留 30 則。
- **同一條線 3 天內只廣播給朋友一次**（2026-11-26 起）：除非新的比這 3 天廣播過的最低價再便宜 10% 以上。
  你的 Telegram 照樣每則都收到。例：福岡 11/24 一天三則（12/01、12/02、12/09 出發），朋友收一則就夠。
  11/21 起 13 則已驗證警報照這條只需要廣播 7 則，換算每月約 41 次，免費額度裝得下。
  log 會出現「…3 天內已經廣播過、這次沒有再便宜 10%，只發給擁有者」。
- **便宜日推播不廣播給朋友**（2026-11-26 起）：只發 Telegram 給你（Telegram 沒送到才用 LINE 發給你）。
  11/26 凌晨一則 KHH-NRT 春節 14,956 的便宜日推播用掉當天的廣播名額，下午已驗證的沖繩 5,115 就
  廣播不出去（事後手動補發）。
  - log 會出現「LINE 額度：…這則只發給擁有者」，這是正常的，不是故障。
- **朋友人數**：程式讀 LINE 前一天的好友統計來算一次廣播用掉幾則；好友少時 LINE 不提供，
  就用 workflow 的 `LINE_RECIPIENTS`（沒設時當 5 人）。朋友人數變了，可以順手改這個值。
- **行程專屬追蹤**（2026-11-27 起，只走 Telegram）：config.yaml 的 `watch_trips` 列你看好的那一趟
  （例：高雄⇄熊本 3/2–3/9）。每 12 小時用 Bright Data 查一次 Google 直飛實價：第一次查到發「開始追蹤」，
  之後比上次通知便宜 3% 以上發「變便宜了」、貴 5% 以上發「漲價了」、查不到直飛發一次「查不到直飛」。
  「漲價了」「查不到直飛」要連續兩次（約 24 小時）都查到才發，跳一下就回來的不吵你（2026-11-29 起；
  11/28 熊本 9,752 → 10,252 → 9,752 讓你連收兩則）；「變便宜了」一查到就發。
  出發日到了自動停；不必在監控航線裡，結果也不進看板（記在 prices.db 的 `trip_watch_checks`）。
  要加、要改、要停，改 `watch_trips` 那幾行就好（config.yaml 裡有註解範例）。
  2026-12-13 使用者取消熊本那一趟（11/27～12/13 追蹤過，最後 9,151），目前沒有追蹤中的行程；
  清單是空的時候不查、每日摘要也不列 `🔎 追蹤中`。
- **半夜靜音**：台灣時間 23:00–07:00 送出的通知改成靜音送達——訊息照常到，手機不響。
- 發送紀錄在 prices.db 的 `line_sends`（每則一筆：時間、廣播或只發給你；廣播的警報另記航線與價格）。

## 3f. 看各服務本月用了多少（2026-11-11 起）

看板最下面有一塊「本月用量（管理用）」，點開就看得到，不用翻 log：

- **Bright Data**：本月送出幾次／5,000 次，其中成功與逾時各幾次。程式會配速用到約 4,750 次。
- **ChocoData**：近 30 天用了幾頁／950 頁、今天幾頁、累計幾頁。額度是一次性還是每月重置不確定，
  程式不猜：點數不足時自動停、之後每天試 1 頁，面板會顯示「MM/DD 起點數不足，每天試 1 頁」；
  恢復了就回到平常配速（＝每月重置），40 天都沒恢復就顯示「確定是一次性額度，已停用」。
- **google-flights2**：近 30 天程式用了幾次／130 次（只在警報驗證不到時才用，常常是 0；手動探測
  不算在內，實際剩餘以 RapidAPI 後台為準）。
- **SerpAPI**：還剩幾次／250 次，以及預計哪天重置（數字來自每日 FSC 快照）。
- **Scrape.do**：本月用了幾點／1,000 點。2027-01-01 起不再自動跑（§3d-5），沒用到的月份不顯示。
- **LINE**：本月廣播幾次、只發給你幾次、今天有沒有廣播過，以及最近一次發送時大約還剩幾則。
  本月還沒發過通知時，剩餘則數會顯示「—」。

數字每小時跟著看板一起更新；哪一項讀不到就不顯示，不會塞假數字。

## 3g. 連假日曆每年更新一次（2026-11-13 起）

看板的「請假 N 天」「🎌連假」標籤和「接下來的連假」清單，都讀 `data/tw_holidays.json`。
目前收 2026–2027 年。**資料沒有涵蓋的年份不顯示標籤**，不會猜，也不會影響價格與通知。

- **什麼時候更新**：人事行政總處每年約 6 月公布隔年的「政府行政機關辦公日曆表」。公布後請 AI
  更新這個檔案（例如：「把 2028 年的辦公日曆加進 data/tw_holidays.json」）。
- **資料來源**：政府資料開放平台資料集 14718；github.com/ruyut/TaiwanCalendar 有整理好的 JSON
  （`data/{年份}.json`），檔案開頭的 `_說明` 記著用的是哪一版。
- **格式**：`off` 列有名稱的放假日（含落在週末的節日）和平日放假；`workdays` 列週末補班日；其餘
  週六日照常放假。2026、2027 年沒有補班日。
- 臨時加放的颱風假不算（那是各縣市當天決定的）。

## 3h. 套件版本（2026-12-29 起鎖住）

每小時的 monitor 都會重新安裝套件，又拿得到所有金鑰。以前沒鎖版本，永遠裝最新的，哪天某個套件被人動了手腳，一小時內就會在
我們這裡執行。現在 `requirements.txt`、`requirements-test.txt` 鎖死每一個套件的版本，附上雜湊，內容對不上就不裝。

- **要不要更新**：不用固定更新。GitHub 通知有漏洞、或過了半年左右，請 AI 跑 `python scripts/update_requirements.py`（只挑
  發布滿 7 天、沒有已公布漏洞的版本），跑完整測試再合併。
- **安裝那一步紅燈、寫 `DO NOT MATCH THE HASHES`**：下載到的檔案跟當初鎖的不一樣。**不要直接改雜湊**，請 AI 查清楚再說。
- **漏洞通知要自己打開**（只有 repo 擁有者能開）：GitHub repo → Settings → Advanced Security → Dependabot alerts → Enable。
  打開後套件有漏洞會寄信。
- 新的 workflow 要裝套件，一律寫 `pip install -r requirements.txt`（跑測試再加 `-r requirements-test.txt`）；直接寫
  `pip install 某套件` 的話測試會擋下來。

## 4. 設定卡：cron-job.org 外部排程（讓更新不再依賴 GitHub 排程器）

> ✅ **狀態：已於 2026-07-07 完成上線**（每小時 `:17`，時區 Asia/Taipei，
> 任務名 FareHunter Monitor）。以下步驟保留，供重建、換帳號或換 token 時照做。

**什麼時候需要**：GitHub 排程命中率持續很差（首頁常掛黃/紅條）。2026-07 實測
命中率一度只有約 7%，因此強烈建議設定。

**步驟 A — 開 GitHub token（2 分鐘）**
1. github.com/settings/personal-access-tokens → Generate new token（Fine-grained）
2. Repository access：**Only select repositories** → 只勾 `HookPKC/farehunter`
3. Permissions → Repository permissions：**只開 Actions: Read and write**
   （Metadata read-only 會自動附帶。**絕對不要開 Contents 或 Workflows**——
   外部服務只需要「按啟動鈕」的權力，不需要「改程式」的權力）
4. Expiration：依你的安全偏好選擇（越短越安全，但要記得換）。**實際到期日
   一律以 GitHub token 頁面顯示為準**——目前線上這顆依設定可能至 2027-07，
   請自行到 github.com/settings/personal-access-tokens 確認。⚠ 不論效期多長，
   立刻在手機行事曆建「到期前 2～4 週」的提醒：「換 FareHunter cron-job
   token」——到期沒換，外部觸發會悄悄失效（cron-job.org 會寄失敗通知、
   healthchecks 超過 grace 也會通知，這兩層是最後防線）。
5. Generate → 複製 token（只顯示一次）。

**步驟 B — 建 cron-job.org 任務（3 分鐘）**
1. cron-job.org 註冊免費帳號（建議在 Settings 開啟 MFA）
2. Create cronjob，逐欄填：
   - **URL**：`https://api.github.com/repos/HookPKC/farehunter/actions/workflows/monitor.yml/dispatches`
   - **Method**（在 Advanced）：`POST`
   - **Headers** 三條：
     - `Authorization` → `Bearer 貼上你的token`
     - `Accept` → `application/vnd.github+json`
     - `Content-Type` → `application/json`
   - **Body**：`{"ref":"main"}`
   - **Schedule**：Every hour at minute **17**（與 GitHub 自己的 :07 錯開；
     同一小時兩邊都跑到也沒關係——guard 會自動跳過重複那次）
   - **Notifications**：開啟 job 失敗通知（email）
3. 按 **Test run** → 應顯示成功（HTTP 204）→ 到 GitHub Actions 應看到
   一筆新的 FareHunter Monitor run。看到就完成了。

**回復方式**：cron-job.org 停用/刪除該 job＋到 GitHub 撤銷 token，系統即回到
純 GitHub 排程狀態，零殘留。

**替代路徑**（若不想把 token 存在第三方）：Google Apps Script 建時間觸發器，
token 存自己 Google 帳號的 Script Properties，用 UrlFetchApp 發同一個 POST。
可靠度同級，但要自己維護一小段程式且沒有現成失敗通知——一般情況不需要。

## 5. 設定卡：healthchecks.io（資料停更時主動 email 你）

1. healthchecks.io 註冊免費帳號 → Add Check，名稱如 `farehunter-monitor`
2. **Schedule**：Period = 1 hour、**Grace = 3 hours**（與首頁紅色門檻一致：
   超過 3 小時沒心跳才通知，避免正常延遲誤報）
3. 複製該 check 的 **Ping URL**（`https://hc-ping.com/…`）
4. GitHub repo → Settings → Secrets and variables → Actions →
   **New repository secret**：名稱 `HC_PING_URL`、值貼 Ping URL
5. 完成。monitor 每次成功（含 guard 跳過）會自動 ping；超過 grace 沒 ping
   到，healthchecks 會 email 你。**secret 沒設之前這功能自動休眠，不影響任何東西。**

**設定後怎麼確認真的通了（一次性，5 分鐘）**
1. 等下一班 `:17` 過後，到 Actions 點開最新的 FareHunter Monitor run，看最後的
   Heartbeat 步驟：log 從「HC_PING_URL 未設定，跳過心跳」變成 curl 執行＝GitHub
   端 OK。
2. 回 healthchecks.io 儀表板：該 check 轉綠、**Last Ping** 顯示幾分鐘前＝接收端
   OK。兩邊都對上就是閉環完成。
3. 順手確認 check 設定：**Period = 1 hour、Grace = 3 hours**。若 Grace 留在預設
   （例如 1 day），偵測會鈍化到失去意義。

**收到 missed-ping email 時的三步判讀**
1. 開首頁看「資料整理於」：若其實很新（<90 分），多半是 healthchecks 端設定或
   單次網路抖動，觀察下一班即可。
2. 真的舊了 → Actions 看 FareHunter Monitor 最近的 run：**零 run**＝觸發層問題
   （查 cron-job.org 儀表板該 job 的執行歷史與 token 是否過期）；**有 run 但紅**＝
   執行層問題（點進去看第一個紅色步驟；「Run monitor」紅且 log 提 401/token
   ＝ Travelpayouts token 過期，去 Secrets 更新 `TRAVELPAYOUTS_TOKEN`；提
   `ReadTimeout`／`ConnectionError` ＝ Travelpayouts 端故障，等它恢復；log 是
   `ArchiveIntegrityError` ＝照 §3b）；
   **run 綠但首頁沒變**＝ deploy 問題（照 §3 Re-run）。
3. 照 §0 三步手動補一次資料，恢復後再回頭追原因。

**收到「DOWN」信但首頁資料很新：自我檢查發現 Google 實價出問題（2026-11-24 起）**

monitor 每輪 commit 之後會做一次自我檢查（`health.self_check`，只讀 prices.db），有問題時心跳改回報
`/fail` 並附上原因，healthchecks 立刻寄「DOWN」信；問題解除後下一次正常回報會寄「UP」信。中間不會
重複寄。原因在 healthchecks 該 check 的 **Events／最後一次回報內容**，Actions 裡 Heartbeat 步驟的
log 也印同樣的文字（「自我檢查發現問題」）。三種問題：

| 問題文字 | 意思 | 怎麼處理 |
|---|---|---|
| 全部 N 條航線已 X 小時沒有新的 Google 實價：… | Google 實價全面中斷（平常最久空 1.8 小時，門檻 3 小時）。警報會變成「尚未經 Google 驗證」、朋友收不到 | 看冒號後面的原因：**解析不到航班（Google 可能改版）**＝要修 `brightdata_flights.parse`，三家共用，找 AI；**都沒拿到頁面**＝金鑰過期或額度用完，看 Bright Data 後台與 `BRIGHTDATA_API_KEY`；**沒有送出任何查詢**＝額度配速歸零或巡檢被跳過，看 monitor log 的「Bright Data 本輪」 |
| XXX-YYY 已 X 小時沒有新的 Google 實價：… | 只有這條線斷了（11/13 起最久 KHH-CTS 17 小時；冷門線查得少時 KHH-NGO 曾到 25 小時，門檻 36 小時） | 「沒有直飛價」多半是這段日子沒班機，觀察即可；「解析不到」「沒拿到頁面」照上一列 |
| 通知連續 2 輪送不出去 | 警報觸發了但 Telegram、LINE 都沒送到（會一直重試） | 看 Run monitor log 的「發送失敗」；Telegram 檢查 `TELEGRAM_BOT_TOKEN`，LINE 檢查 `LINE_CHANNEL_ACCESS_TOKEN` 與本月額度 |

自我檢查程式本身出錯時也會回報 `/fail`（「自我檢查程式出錯」），避免壞掉的檢查一直說正常。
**快取價（Aviasales）停更不在這裡**：整輪抓不到時 monitor 會變紅（上面的 missed-ping），個別航線
停更看首頁的黃／紅提示條。

## 6. 安全守則（重要）

- **不要**把任何 token 貼進與 AI 的對話（真的需要時，用完立刻刪）
- cron-job.org 的 token **只給 Actions 權限**，永遠不給 Contents / Workflows
- 懷疑 token 外洩 → github.com/settings/tokens 立即 **Revoke**，再開新的換上
- token 90 天到期前照行事曆提醒換新（cron-job.org 編輯 job 換 header 即可）

## 7. 沒有 AI 之後的日常維護（每週 1 分鐘）

- 每週開一次首頁：沒提示條＝健康，關掉即可
- （每月一次，可選）Actions → **Archive DB** 最近一次 run →「Archive old
  observations」步驟的最後兩行：現行檔平常在約 37–45 MiB 之間起伏（大約每
  2–3 週 VACUUM 一次，會掉回 37–40 上下）。超過 48 MiB，或封存檔編號到 `observations-008.db`，
  就找 AI 看（原因見 ADR 0002「已知限制」）。2026-11-23 起 Aviasales 快取價改成「沒變就不重寫、每 6 小時
  至少一筆」，monitor log 的 Run summary 有 `unchanged`（這輪跳過幾筆同價）；每天成長應該在約 0.3 MB
- 收到 healthchecks 或 cron-job.org email → 照第 0 節三步走
- 三步走了還是不行 → `docs/PLAYBOOK.md` 案例 1-6 有完整排查法
  （順序：Scheduled run 是否存在 → workflow state → 手動 dispatch 是否正常）

## 8. 親友問：「點進 Google Flights，價格怎麼跟你網站不一樣？」

可以直接這樣回（複製貼上也行）：

> 這個網站顯示的是「**最近觀測到的低價**」，不是即時報價——有的價每小時
> 更新、有的一天或一週才核對一次。點進 Google Flights 看到的是**當下即時
> 搜尋**的結果，票價本來就隨時在變，所以兩邊常常不同：有時 Google 更便宜
> （趕快訂！），有時變貴了（代表低價已經消失）。網站的用途是**提示你
> 「這條航線最近出現過什麼好價、值不值得現在去查」**，最終價格永遠以
> Google Flights 點進去看到的為準。

這不是故障，不用回報、不用修。頁面上的「≈」「約」「近期觀測」「以 Google
Flights 為準」字樣就是在標示這件事。

**我們的價格是去程和回程都直飛**，2026-12-25 起通知和看板的連結點進去也只列去回都直飛的航班（上面有「直達」
篩選），兩邊是同一種價格。把「直達」取消就會看到更便宜、但要轉機的票。

## 9. 系統防護總覽（給未來接手者的地圖）

| 層 | 元件 | 守什麼 |
|---|---|---|
| 觸發 | GitHub schedule `:07` ＋（建議）cron-job.org `:17` | 兩個獨立失效域互為備援 |
| 免疫 | 55 分鐘防重複 guard（fail-open） | 多觸發源不重複燒 API；guard 壞掉時寧可重複、絕不停擺 |
| 偵測（使用者） | 首頁黃/紅新鮮度提示 | 任何人都能看出資料是舊的 |
| 偵測（Hook） | healthchecks 心跳 ＋ cron-job.org 失敗通知 | 停擺 3 小時內 email 到你 |
| 容量 | Archive DB 每日封存（ADR 0002） | `prices.db` 不會撞到 GitHub 100 MiB 單檔上限 |
| 復原 | 本 RUNBOOK 第 0 節三步 | 人類 30 秒可執行 |
