# ADR 0005：第三方「更多機票 API」比較表的對照——ChocoData 經通用擷取可補 Google 實價

- 狀態：**評估完成**（2026-11-13）；ChocoData 沒有專用機票端點，但通用擷取 `universal.get` 抓 Google Flights **4/4 與 Bright Data 一致**——**已接入，短期補冷門線**（見文末「接入」）
- 輸入：使用者提供的外部調研比較表「FareHunter 更多機票 API」（2026-11-13，Muse 頁面，
  AI 產生、未經驗證）。本 ADR 只記對照結論，不轉載全文。
- 相關：ADR 0001（SerpAPI deals）、ADR 0003（13 種免費來源實測、fli 觀察期）、
  ADR 0004（Bright Data）

## 背景

比較表列了 20 多家機票 API／擷取服務，結論是「免費做每天監控夠、每小時只有自架 fli」。
它是從零開始調研、沒讀過本專案的實測紀錄，所以有幾處跟我們的現況對不上。這份 ADR 把
「哪些已經有答案」「哪些真的是新的」分開，以後再看到同類清單時先讀這份，不要重跑。

## 比較表過時或不適用的四處

1. **Bright Data「只有二手資料、未實測」**——過時。ADR 0004：2026-10-31 起在正式環境
   跑 Web Unlocker 抓 Google Flights，直飛最低價與 fli 日曆 8/8 相同；免費每月 5,000 次、
   每月 1 日重置，配速目標 95%（4,750 次），單輪上限見 `brightdata_flights.py`。
2. **「沒有來源驗證過樂桃／虎航／星宇查得到」**——已被正式資料推翻。正式 `prices.db`，
   `source='google' AND fare_class='any'`，觀測時間 2026-11-06T05:18Z ～ 2026-11-13T05:18Z
   （共 1,413 筆；brightdata 1,382、serpapi 30、scrapedo 1）。依 `carriers` 計次（聯營
   一筆可算多家）：GK 469、IT 323、MM 161、TR 159、FD 132、AK 75、SL 64、BR 13、CI 8、
   JX 7、VZ 2。
3. **「fli 是唯一無上限的免費路徑」**——不足以當主力。ADR 0003 第二階段報告
   （`python -m farehunter.fli_calendar report data/fli 14`，2026-11-13 跑，28 輪）：
   日曆有價 85.4%（標準 ≥95%，**FAIL**；KHH-NGO 84/140＝60%、KHH-OKA 100/140＝71%）；
   日曆價與參考價 ±2% 內 94.4%（PASS）；封鎖 0 次（PASS）。比較表提到 2026-08 起 Google
   改版、fli 每次回的筆數變少，跟這裡的缺價現象一致但沒有單獨證實因果。
4. **「每小時 12 航線 × 24 × 30 ＝ 8,640 次／月」**——框架不適用。那是假設單一付費來源
   每小時全掃。本專案是 Travelpayouts 每小時免費當主力；Google 實價只用在警報前驗證＋
   每小時巡檢（每天約 160 頁，ADR 0004），瓶頸不在呼叫次數。

## 已有答案、不要重做的

ADR 0003 表格已實測或確認拿不到：fli、Kiwi 公開 MCP、虎航官網日曆（價格語意不合；2026-11-21 起
只當收集與巡檢線索，見最後一節）、fast-flights、
Trip.com 日曆、SerpAPI `google_travel_explore`、Travelpayouts 其他端點與 `market`、
Amadeus Self-Service（已停）、Kiwi Tequila／Skyscanner／Duffel（要審核或公司帳號）、
Kiwi 網站 GraphQL 日曆、捷星 farecache、Skyscanner 月曆（Actions 上 403）、星宇月曆、
Bright Data。

**Apify、Ignav 不在此列**：ADR 0003 記的是「需要使用者註冊，未測」，到現在仍然沒測過。

## 真正的瓶頸

不是額度，是**冷門線的 Google 實價太少**。同上區間、同條件，各航線筆數：

| 航線 | 筆數 |
|---|---|
| KHH-NRT | 522 |
| TPE-NRT | 341 |
| TPE-KIX | 301 |
| KHH-KIX | 75 |
| KHH-OKA | 58 |
| KHH-FUK | 42 |
| KHH-CTS | 38 |
| KHH-NGO | 36 |

傳統航空（`fare_class='full'`）的 Google 實價同區間只有 25 筆，PR #25 才開始系統性累積。
新來源的價值要用「能不能多補冷門線／傳統航空」衡量，不是「能不能每小時跑」。

## 比較表裡真正新的三家

| 來源 | 比較表的說法（未經本專案驗證） | 判定 |
|---|---|---|
| **ChocoData**（Google Flights 端點） | 每月 5,000 credits、每次 5 credits ≈ 1,000 次；曾有「每月 vs 一次性」說法衝突；靜態金鑰、有 Python SDK | **首選試接**：Google 來源，價格語意跟 Bright Data 相同（google 觀測價精確），不動六處價格語意 |
| **google-flights2**（RapidAPI, DataCrawler） | 每月免費 150 次；CalendarGrid＝去程×回程二維價格表 | **次選**：一次看一整段日期，冷門線每週掃一次額度夠；單一小廠商，先實測 |
| **ReefAPI**（`price_graph`） | 1,000 credits 一次性、不過期；票價來源不公開；2026-02 才上線 | 只適合一次性測試，不排進自動流程 |

不採用：

- **Decodo**（Skyscanner 擷取）：價格是 Skyscanner 語意，跟 google／快取兩種都不同，
  要另開語意；回傳是 HTML、parser 要自己寫。
- **LetsFG MCP**：免費管道走 MCP／OAuth，沒有可放 GitHub Actions 的靜態金鑰，不能無人值守。
- **付費方案**（Sky-Scrapper、FlightPowers、SearchApi、HasData、Duffel 等）：瓶頸不在額度，
  現在不需要付費。
- 比較表「避開清單」（Aviation Edge、Tripgic、AeroDataBox、OpenSky 等）與我們的認知一致。

## ChocoData 試接前必須先確認（不要寫死）

1. **實際扣點**：一次 Google Flights 查詢到底扣幾 credits、額度是每月重置還是一次性。
   「1,000 次 ≈ Bright Data 的兩成」只在「一次查詢＝5 credits、每月重置」時成立。
2. **回傳有沒有航空公司名稱**：驗證與 LCC／傳統航空分類都靠 `carriers`，沒有就不能用。
3. **價格對得上**：同一輪、同一趟（去回日）跟 Bright Data 比，沿用 ADR 0003 的 ±2% 標準，
   航線先用冷門線 KHH-CTS、KHH-NGO、KHH-FUK。
4. **金鑰不外洩**：repo 公開、Actions 紀錄公開；secret 名稱定為 `CHOCODATA_API_KEY`，
   回應原文與金鑰一律不印出。

試接方式：使用者註冊後，先做手動觸發的一次性探測（新增腳本＋workflow，不動正式流程）；
結果過關再另外提案接進巡檢。

## 若未來要重新評估

- fli 日曆有價比例回到 ≥95% → 回 ADR 0003 第二階段，重新考慮它當主力。
- Bright Data 免費層變動 → 先試 ChocoData／google-flights2 補位，不急著付費。
- 冷門線 Google 實價筆數追上熱門線 → 新來源的價值下降，可以不接。

## 2026-11-13 ChocoData 實測結果：不採用

使用者註冊並存好 secret `CHOCODATA_API_KEY` 後，用一次性 workflow `Probe ChocoData` 探測
（run 43385166572、43385381300、43385535411；探測腳本與 workflow 已刪除，見 git 歷史 #27/#28）：

- 呼叫格式：`GET https://api.chocodata.com/api/v1/{target}/{resource}?api_key=…`（官方 SDK
  `chocodata` 0.1.0；金鑰在網址查詢參數，header 認證回 401）。
- `google/flights`、`google_flights/search` 等 6 個候選全部 404 `unknown_target`。錯誤回應附了
  **全部 497 個可用端點**，其中跟 Google／旅遊有關的只有：`google.search`、`googlenews.*`、
  `googleplay.*`、`agoda.*`、`airbnb.*`、`expedia.hotel/search`、`kayak.hotel/search`、
  `priceline.hotel/search`、`tripadvisor.*`——**沒有 Google Flights，也沒有任何機票端點**。
- `kayak/search` 不帶參數回 400 `invalid_params`，唯一必填是 `location`（單一地點＝住宿搜尋的
  形狀，不是出發地＋目的地的航班搜尋）。
- 404 與 400 的回應 header 都是 `Spb-Cost: 0`：打錯路徑、缺參數不扣點；三輪探測共花 0 點。

當時的結論「不採用」只看了專用端點，**漏查通用擷取端點**，見下一節。

## 2026-11-13 補查：通用擷取 `universal.get` 可以抓 Google Flights

使用者問「完全沒有機會嗎」，補查（run 43386107658，0 點）：把 497 個端點全部列出，對疑似通用
擷取與旅遊 search 端點各打一次不帶參數的請求。`agoda／expedia／kayak／priceline.search` 必填都是
`location`（住宿）；**`universal.get` 唯一必填 `url`**——給網址抓頁面。

用它抓 Bright Data 同一個網址（`brightdata_flights.search_url()`），用同一個 `parse()` 解析
（run 43386372844、43386513149、43386517867、43386521548）：

| 行程 | ChocoData 直飛最低 | Bright Data（同一趟） | 差 |
|---|---|---|---|
| KHH-NGO 2026-12-07～12-12 | 8,310 IT | 8,310 IT（06:17Z） | 0 |
| KHH-CTS 2027-01-11～01-16 | 28,212 SL | 28,189 SL（06:17Z） | +0.08% |
| KHH-NGO 2027-01-13～01-18 | 16,710 IT | 16,710 IT（04:17Z） | 0 |
| KHH-CTS 2027-01-02～01-07 | 27,311 IT | 27,311 IT（04:17Z） | 0 |

- **4/4 在 ±2% 內**（ADR 0003 標準），航空公司也一致；ChocoData 抓的時間是 07:31–07:33Z，
  比 Bright Data 晚 1–3 小時，所以 CTS 那筆 +23 元合理。
- 回應 JSON：`url`、`content_type: html`、`html`（約 2.05 MB，已是 JS 渲染後的頁面，含
  10–14 個 `round trip total` aria-label）。不用加 `render_js` 之類的參數。
- **每次 `Spb-Cost: 5`**，約 2–8 秒；`X-Concurrency-Limit: 10`。四次共 20 點。
- 「每月 5,000 credits＝1,000 次」的**次數換算成立**；「每月重置還是一次性」API 回應看不出來，
  要看 ChocoData 後台（剩餘點數與重置日）。

結論：ChocoData 等於一個**小號的 Bright Data**（同一個網址、同一個解析器、同一種 google 價格
語意），每月約多 1,000 頁，可以專門分給冷門線巡檢。接入方式（配速、帳本 provider、只跑冷門線）
另案提案，不在本 ADR 決定。探測腳本與 workflow 已刪除（git 歷史 #27/#28/#30/#31）。

## 2026-11-13 接入：一次性額度，短期補冷門線

後台 Billing 的方案卡寫「1,000 requests (one-time)」、「Forever free on signup」：免費點數是
**註冊時一次性**的（同頁「Credits granted this month 5,000」應是註冊當月的紀錄；12/1 看餘額有沒有
回到 5,000 即可確認）。所以不做長期整合，只用這批點數把冷門線的 Google 實價補一段時間，給 NGO／CTS
門檻重算與傳統航空門檻用。

- 實作：`src/farehunter/chocodata_flights.py`（`ColdSweeper`）；`runner.py` 在 Bright Data 巡檢
  **之後**呼叫（不重查它這輪剛查過的行程；Aviasales 全滅的輪次不跑，帳本不會被 commit）；
  `monitor.yml` 加 secret `CHOCODATA_API_KEY`。
- 只查 `COLD_ROUTES`＝KHH-CTS、KHH-NGO、KHH-FUK、KHH-OKA。候選＝本輪快取最便宜的直飛來回，
  再用 `anchor_trips` 補到 12 趟；固定日期往後錯開 4 天，跟 Bright Data 的日子交錯（不錯開時，
  用正式資料模擬一天只有 14 趟沒被「24 小時內查過」擋掉，錯開後 36 趟）。
- 額度：每輪 2 頁、每天 30 頁、累計 950 頁（`api_usage` provider='chocodata'），約 32 天用完；
  ChocoData 回點數不足（402 或錯誤碼含 credit／insufficient／quota／balance）本輪立刻停。
- 寫入：沿用 Bright Data 的 `parse()`／`select()`，provider 改成 'chocodata'、source 仍是
  'google'；含傳統航空那筆（fare_class='full'）。排名的可靠度與新鮮度都依 source 查表，不受影響。
- 金鑰在網址查詢參數：連線錯誤只留例外類型（`from None`），HTTP 錯誤訊息遮掉金鑰的原文與三種
  網址編碼；預期外的例外只記類型。測試鎖住這幾點。

## 2026-11-14 google-flights2（RapidAPI）：接成警報的第二驗證來源

使用者訂閱 BASIC（$0）並存好 secret `RAPIDAPI_KEY`。探測（workflow `Probe RapidAPI`，共 6 次）：

- 額度：回應 header `X-RateLimit-Requests-Limit: 150`，約 30 天重置；參數錯誤（400 類）也扣 1 次。
- `GET /api/v1/searchFlights`（`departure_id`、`arrival_id`、`outbound_date`、`return_date`、
  `currency=TWD`…）可用。跟 Bright Data 同一小時（06:17Z 查、06:42Z 比）的兩趟，4 個價格完全相同：
  KHH-NRT 11/30–12/07 捷星 11,114、泰亞航 13,087、華航 14,468；KHH-OKA 01/15–01/17 捷星 7,478。
- 回應的坑：`stops` 連轉機航班都是 0（直飛要看 `flights` 只有一段）；`price` 可能是 "unavailable"。
  航空公司代碼取班號前綴，不用名稱對照（所以聯合航空這類 Bright Data 對照表沒有的也讀得到）。
- 附帶 `priceHistory`：Google 的 low／typical／high 區間與 61 天走勢。**這次沒有存**，之後可拿來
  補冷門線的「Google 判定」。
- `getCalendarGrid`（去程×回程價格表）：必填 `departure_id`／`arrival_id`（`origin`／`destination`
  會被退回）。不帶範圍時回預設的近 7 天；帶 `start_date_x/end_date_x/start_date_y/end_date_y`
  回 `Something went wrong`（2026-11-14 試一次，沒再追）。
- `getCalendarPicker`：**可用**。`departure_id`、`arrival_id`、`start_date`、`end_date`、
  `trip_type=ROUND`、`trip_days=5` → 一次回 62 天、每天一筆「出發日＋5 晚」的最低價。KHH-NGO
  有直飛的日子跟當天的 Bright Data／ChocoData 直飛價一致（12/02 10,910、12/09 9,110、12/12 12,237、
  12/14 9,910、12/21 18,561、12/23 12,910、12/30 12,810）。**但它是含轉機的最低價、沒有航空公司**：
  沒有直飛的日子回的是轉機價（一整排 13,359／13,442），有直飛但轉機更便宜的日子也回轉機價
  （01/13 回 13,359，直飛是 16,710）；`stops=1` 參數被忽略。所以**不能當直飛的 Google 實價寫入**，
  只能當「哪幾天可能便宜」的線索，交給 Bright Data／ChocoData 去查實價。尚未接入。

接入（`src/farehunter/gflights2_flights.py`）：`Verifier` 繼承 Bright Data 的同一套流程
（`brightdata_flights.Verifier` 的 provider／parse／額度改成可由子類別換掉），provider='gflights2'、
source 仍是 'google'。`runner` 只在 Bright Data 之後警報仍不是 VERIFIED 時才問它；查到同航空的
直飛價就照實價重判（不便宜不發），查不到照原狀態（未驗證→只發給擁有者）。額度每輪 2、每天 6、
近 30 天 130 次；不巡檢。

> 2026-12-25 起驗證一則要查兩次（搜尋＋回程清單），價格才是去回都直飛的（ADR 0004 文末）。額度改成每輪 2 則、
> 每天 10 次，近 30 天仍是 130 次；Picker 在近 30 天用量 ≥ 90 次（原本 65）時讓給驗證。

## 2026-11-14 Picker 線索：告訴巡檢先查哪幾天

> 2026-12-14 曾因比較方法算錯被關掉、當天改回；更正後的比較見文末「Picker 線索：誤關後改回」。

使用者確認：Picker 價只當線索；**只要直飛**，挑出來的日子要 Bright Data／ChocoData 查到直飛實價才算，
查不到就丟掉、不寫入、不發警報。CTS 不抓；固定 5 晚。

四條冷門線抽查（Picker 價 vs 資料庫裡同一趟近兩天的直飛實價）：KHH-OKA 13 天有 11 天相同（另 2 天
的實價是前一天查的，差 1–6%）；KHH-NGO 有直飛的 7 天全相同；KHH-FUK 11 天只有 5 天相同、KHH-CTS
4 天只有 1 天，其餘是便宜 4,000–15,000 的轉機價。Picker 價含轉機，所以不會高於直飛實價。

實作：

- `calendar_hints.py`（挑）＋`storage.calendar_hints` 表（存）。價格、看板、警報、統計都不讀這張表。
- `gflights2_flights.refresh_hints`：KHH-OKA／NGO／FUK 各 2 段（每段 62 天，共約未來 4 個月），每段
  7 天重抓一次、每輪最多抓 1 段。跟警報驗證共用額度：近 30 天用量 ≥ 65 或當天 ≥ 3 次就不抓，留給
  驗證。每月約 26 次。回應只收「回程＝去程＋5 晚、日期在範圍內、價格為正數」的列。
- 巡檢（Bright Data 與 ChocoData）：每條線把線索價最低的幾天排在候選最前面（Bright Data 6 天、
  ChocoData 12 天），之後才是快取候選與固定日期。過濾：最近查了沒有直飛的星期幾不挑（KHH-NGO 只剩
  週一、週三）；線索價超過門檻 ×1.25 的不挑；線索超過 9 天沒更新就不用（Picker 壞掉時自然退回
  固定日期）。
- 線索日查到直飛實價 → 照既有流程寫入（那是真的直飛價）；沒有直飛 → 不寫入，並記成那個星期幾
  沒有直飛。警報只看直飛實價與快取價，跟線索無關。
- 用當天的 Picker 資料加正式 prices.db 模擬：KHH-NGO 挑到的 8 天全是週一、週三且等於直飛實價；
  KHH-OKA 10 天裡 3 天還沒查過（含 12/13 線索價 5,884，低於門檻 6,500）；KHH-FUK 11 天裡 3 天還沒
  查過、3 天其實是轉機價（直飛 15,381–25,291）。
- 探測 workflow 與腳本已刪除（git 歷史 #35、#38）。`getCalendarGrid` 不再追。

## 2026-11-21 虎航官網日曆：只收集、當巡檢線索

使用者問「虎航或一般航班有特賣時就很便宜，可以定期去看嗎？」。ADR 0003 不採用虎航官網日曆，是因為
它的價格是**單程、未稅**，不能當直飛來回實價；這裡也不當實價，只用在兩件不碰價格語意的事。

2026-11-20 探測（GitHub Actions 上一次性跑，桃園、高雄各 1 個請求，各約 1 秒、不用金鑰）：

- 一個機場一次回所有進出航線、約一年份的每日最低價（桃園 16,637 列、高雄 9,768 列）。我們 8 條線
  去回兩向都有：熱門線約 340 天，CTS 182 天、FUK／NGO 約 147 天（不是天天飛）。
- 跟資料庫裡同一趟的 Google 直飛實價配到 91 趟：「官網去程＋回程」通常比實價少 1,100–2,900，
  各線中位數 KHH-NRT 1,113 到 KHH-CTS 2,913，大致是來回的稅和雜費。
- 每列有更新時間，最舊的是 9 天前：少數日子會過時，有幾趟官網價反而比實價高。
- 當天就看到 KHH→OKA 單程 999 的促銷日（12/3、12/8–12/11）。

實作：

- `tigerair_calendar.py`：每輪 monitor 抓桃園、高雄 2 個請求（每天 48 次），只留我們航線的
  去回兩向。`tigerair_fares` 表**只在價格變了才寫一筆**（從日曆上消失的日子不記），出發日過了
  30 天的刪掉。價格、看板、警報、統計都不讀這張表。
- **收集 1–2 週、不發任何通知**：看特賣多常出現、跌多少、撐多久，再提特賣提醒的方案。
- **巡檢線索**：每條線從這一輪抓到的資料挑「去程＋住 2–10 晚的回程」加總最低的組合，每個去程日
  取一個（同價取接近 5 晚），加總＋1,000（各線稅費中位數最低的一條取整）仍超過門檻 ×1.25 的不挑。
  Bright Data 每條線排 4 個、ChocoData（只有冷門線）排 8 個，放在 Picker 線索之前：虎航在這些航線
  只飛直飛，比含轉機的 Picker 準。CTS 也有（Picker 不抓 CTS）。
- 線索日查到直飛實價 → 照既有流程寫入；沒有直飛 → 什麼都不寫。查到的實價會不會發警報照舊：
  `sweep_alerts` 航線（CTS／FUK／OKA／NGO）看門檻，其他四條線只寫進價格資料、不從巡檢發警報。
- 抓不到（虎航改版、擋掉、逾時）只少了這份線索，巡檢照舊；Aviasales 全滅的輪次不抓（不會 commit）。
- 測試一律不連外：`tests/conftest.py` 把預設抓取換成一律失敗，要測抓取結果的測試明確傳 fetcher。
- 探測 workflow 與腳本已刪除（git 歷史 #46）。捷星官網 farecache 2026-12-25 照同樣方式接上（見文末）。

上線後第一天（2026-11-21）：

- 第一輪記全年 4,376 筆，之後**每小時 240–270 筆變化**（更新時間都是當天、漲跌各半，約三成在兩個
  價格間來回跳），prices.db 每小時多長約 30–40 KB（一天約 0.7 MB）。封存（ADR 0002）管不到這張表，
  照這速度幾天內會碰到 48 MiB 的重新評估線。改成**只記未來 120 天內出發的日子**（約佔變化的四成）、
  **變化紀錄只留 14 天**（更早的每格只留最新一筆）；正式資料試算 4,883 → 1,783 筆，之後約停在 3 MB 內。
  巡檢線索不受影響（用當輪抓到的全年資料）。
- 第一輪的 2 則巡檢警報（KHH-FUK 6,781、KHH-NGO 7,210）都來自虎航線索日。
- 線索日的實價比「官網去回加總」多 2,400–6,600，比探測時隨機配對的 1,100–2,900 大：官網最低價
  （例如 999）挑出來的多半在 Google 上訂不到（可能賣完或沒更新）。特賣提醒不能直接看官網價。

## 2026-11-22 ScrapingAnt 實測：抓 Google Flights 跟 Bright Data 3/3 完全一致

為什麼找：ChocoData 是一次性額度，約 12 月中用完；冷門線的 Google 實價會掉回只剩 Bright Data。
要找**每月重置**的免費來源。ScrapingAnt 免費方案每月 10,000 點、不用信用卡，週期從註冊日起算
（這個帳號是每月 22 日）。

探測（run 44971164562，一次性 workflow，已刪除）：用 Bright Data 同一個 `search_url()`／`parse()`／
`select()`，請 ScrapingAnt `/v2/general`（`browser=true`、預設機房 proxy、金鑰放 header `x-api-key`）
抓 prices.db 裡同一小時剛查過的 3 趟：

| 行程 | ScrapingAnt | 同一小時的 Google 實價 | 頁面 |
|---|---|---|---|
| KHH-FUK 12/11–12/16 | 8,173（直飛 4／18 個行程） | Bright Data 8,173 | 2.6 MB、6.1 秒 |
| KHH-NGO 12/12–12/16 | 9,110（直飛 2／10） | ChocoData 9,110 | 2.5 MB、17.9 秒 |
| KHH-NRT 12/07–12/10 | 8,490（直飛 14／18） | Bright Data 8,490 | 2.7 MB、19.8 秒 |

- **價格 3/3 完全相同**，目標站都回 200，機房 proxy 就夠（沒用到住宅 proxy）。
- `/v2/usage` 前後 10,000 → 9,970：**每頁 10 點**，每月約 1,000 頁（每天約 30 頁），跟 ChocoData 的
  每天 30 頁同級，而且每月重置。
- 每頁 6–20 秒；免費方案同時只能 1 個請求，所以每輪頁數要少（跟 ChocoData 一樣每輪 2 頁）。
- 價格語意跟 Bright Data 相同（google 觀測價精確），不動六處價格語意。接入另案提案。

## 2026-11-22 ScrapingAnt 接入：第三個冷門線巡檢，接替 ChocoData

- `scrapingant_flights.py`：沿用 `chocodata_flights.ColdSweeper` 整套巡檢（只查 CTS／NGO／FUK／OKA、
  虎航與 Picker 線索優先、快取候選、固定日期補滿、沒飛的星期幾避開），只換 provider（'scrapingant'）、
  抓取（`/v2/general`、`browser=true`、金鑰在 header）、額度、固定日期錯開 2 天（Bright Data 0、
  ChocoData 4）。`ColdSweeper` 因此改成可由子類別換掉這幾項。
- **24 小時內三家誰拿過這趟的頁面都不再查**（2026-12-25 起改看 ADR 0007；Bright Data／ChocoData／ScrapingAnt 互相看得到），
  沒飛的星期幾也三家共用。
- **配速照實際剩餘點數**：每輪先查 `/v2/usage`（不扣點），留 500 點緩衝，剩下的頁數平均分到重置日；
  今天最多「(剩餘頁數＋今天已用) ÷ 含今天的剩餘天數」，每輪最多 2 頁。查不到剩餘點數時退回每天 30 頁、
  近 30 天 950 頁。點數用完（402／訊息含 credits、quota、exceed）本輪立刻停。
- 查到的實價跟其他巡檢一樣進 `_sweep_alerts`（SWEEP_PROVIDERS 加入 scrapingant）。
- 看板用量面板加一列（近 30 天程式用量／950）。
- 不拿來做警報驗證：11/14 起 31 則警報 29 則已驗證，google-flights2 近 30 天才用 18／130，不缺。


## 2026-11-23 ScrapingAnt 出口固定美國

- 接入後兩天成功率約 41%（11/22 31 頁 13 頁解析到、11/23 17 頁 7 頁）。PR #60 加的頁面摘要在 10:17 那輪
  抓到兩種失敗：標題「Before you continue」的 **Google 同意頁**（預設機房 proxy 隨機出口，換到歐洲 IP
  時就會跳），以及約 200 萬字、標題正確卻解析不到航班的頁面（ChocoData 同一輪也有一次，原因未定）。
- 改法：`/v2/general` 加 `proxy_country=US`（`scrapingant_flights.PROXY_COUNTRY`）。幣別與語言由網址的
  `curr=TWD&hl=en&gl=tw` 決定，跟出口國家無關。配速照 `/v2/usage` 的實際剩餘點數，若指定國家改變了
  每頁點數，配速會自動跟上。
- 驗證：上線後兩天看每日成功率與 log 裡「Before you continue」是否消失；若美國出口不支援
  （請求被拒）或成功率沒改善，改回隨機出口並另查第二種失敗。

## 2026-11-24 ChocoData 額度不寫死成「一次性」：點數不足時自動偵測

- 證據互相矛盾：後台方案卡寫「1,000 requests (one-time)」，外部比較表寫「每月 5,000 credits」，
  API 回應只有每頁扣幾點（`Spb-Cost: 5`），沒有剩餘點數與重置日。原本照一次性寫死「累計 950 頁就停」
  （約 12/15）；若其實每月重置，之後每月約 1,000 頁會白白放著——近 7 天 ChocoData 提供冷門線 27–36%
  的 Google 實價（CTS 41／115、NGO 38／124、FUK 102／291、OKA 79／296）。
- 改法（`chocodata_flights`）：
  - 上限從累計 950 改成**近 30 天 950 頁**，每天 30、每輪 2 不變。
  - 回「點數不足」→ 記進 `provider_exhaustion`（第一次與最近一次的時間），之後**每 24 小時試 1 頁**：
    拿到頁面（即使解析不到）＝點數恢復，清掉紀錄、回到平常配速，log 記「點數恢復了」；
    第一次不足後 **40 天**都沒恢復＝確定是一次性，不再試（要重新啟用就刪掉那一列）。
  - 看板用量面板：近 30 天用量、累計，以及「MM/DD 起點數不足，每天試 1 頁」／「確定是一次性額度，已停用」。
    舊格式 data.json（部署與下一輪 monitor 之間）照樣顯示得出來。
- 一次性的話結果跟原本一樣（約 12 月中停），只多每天 1 次被拒絕的請求；每月重置的話冷門線不會中斷。

## 2026-11-26 ScrapingAnt 美國出口回 502 時退回隨機出口

- 出口固定美國之後（11/23 12:17 UTC 起）解析率 42% → 62%；扣掉三家都解析不到的遠期日子約 75%。
- 11/24 13:17 UTC 起美國出口常回 **HTTP 502 Bad Gateway**（ScrapingAnt 連不到 Google）：11/25 24 次只有
  6 次拿到頁面，**但拿到的 6 頁全部解析成功**。
- 改法：`scrapingant_flights.fetch` 回 502／503／504 時，同一次改用不指定國家的出口再試一次（只試一次）；
  其他錯誤、點數用完不重試。美國通的時候照用，不通時退回隨機出口（11/22–23 約 42%）。
- 代價：每次 502 多一個請求（約 30–40 秒）；502 會不會扣點不確定，配速照 `/v2/usage` 實際剩餘點數，不會超用。

## 2026-12-14 Picker 線索：誤關後改回（比較方法的錯誤與更正）

- 經過：當天早上比較「線索日 vs 其他方式挑的日子」，得到「福岡、沖繩線索日沒有一趟直飛低於門檻」，
  於是關掉 Picker（#85，`calendar_hints.ENABLED = False`）。同一天使用者追問「Picker 是不是還是有好處」，
  重查發現比法錯了，改回打開。
- 錯在哪：分組看的是「calendar_hints 表裡有沒有這一趟」。但 Picker 回傳範圍內**每一天**的「出發日＋5 晚」，
  等於把所有住 5 晚的行程都算成線索日，巡檢的固定日期（`anchor_trips`，也是 5 晚）全被算進去。
  福岡最低的線索價 9,680 高於挑選上限 8,875（門檻 ×1.25），Picker 其實一天都沒挑；「福岡線索日 50 趟」
  全是固定日期。「近 7 天 234 趟裡 110 趟是線索日」也是同樣的錯。
- 更正後的比法：11/28 起的 Google 直飛實價（`source='google'`、`stops=0`），出發日限在線索涵蓋的範圍，
  分三組：Picker 真正會挑的（線索價 ≤ 門檻 ×1.25，即 `pick` 的上限）、其他住 5 晚（固定日期為主）、
  非 5 晚（快取候選與虎航官網線索）。

  | 航線（門檻） | Picker 真正會挑的 | 其他 5 晚（固定日期為主） | 非 5 晚（快取＋虎航官網） |
  |---|---|---|---|
  | KHH-FUK（7,100） | 0 趟（沒挑） | 51 趟，中位數 16,380，≤ 門檻 0 | 38 趟，中位數 7,830，≤ 門檻 10，警報 9 |
  | KHH-NGO（7,700） | 4 趟，中位數 7,409，≤ 門檻 2，警報 1 | 23 趟，中位數 16,326，0 | 23 趟，中位數 8,810，2，警報 1 |
  | KHH-OKA（5,000） | 12 趟，中位數 5,564，0（5 趟在門檻 +10% 內） | 8 趟，中位數 7,964，0 | 58 趟，中位數 5,714，8，警報 6 |

- 合併前的 log 對得上：Bright Data 每輪排 7 個線索日（名古屋 1、沖繩 6、福岡 0）。
- 結論：Picker 花的額度小，名古屋命中率最高、沖繩挑的日子很接近門檻；關掉後名額主要讓給固定日期，
  而固定日期三條線 82 趟沒有一趟 ≤ 門檻。google-flights2 也不緊：近 30 天 Picker＋警報驗證共 68 次，
  程式上限 130。所以改回 `ENABLED = True`；開關留著（False 時不抓、不挑，log `skipped: off`）。
- 真正沒產出的是固定日期，之後另外評估（例如冷門線少排幾個、或換住宿天數）。
- 教訓：評估「某方法挑的日子」時，要照那個方法實際的挑選條件分組（上限、排序、每輪幾個），
  不能只看資料表裡有沒有那一列。

## 2026-12-25 ZenRows：實測過關，專補「同期查過最少」的出發日

- **為什麼找**：同期低價（ADR 0006）要有 10 趟以上同期價格才能判斷，而 12/24 有四成多的出發日湊不滿
  （未來 120 天、八條線合計 944 個出發日缺 410 個；三、四月與 KHH-OKA／KIX 最缺）。其他來源多半在查
  快取與虎航官網最便宜的那幾天，補不到。
- **比較**：找過約 15 個新來源（Apify、Firecrawl、Scrapfly、Browserless、Ignav、FlightPowers、
  Cloudflare Browser Run 等）。先試 ZenRows：免費方案每月 5,000 點、不用信用卡、每月重置、被擋不扣點。
  其他：Apify 要另寫解析、靠第三方維護；Ignav 只有一次性 1,000 次；FlightPowers 每月 10–50 次；
  Cloudflare 走機房 IP，可能常被 Google 擋，之後不夠再試。
- **實測**（12/24，只在工作分支跑，已刪除）：抓 google.com 規定要開住宅 IP（不開回 400 REQS002、不扣點），
  一頁 10 點；住宅 IP 12 次全部拿到頁面、2–5 秒。第二輪 10 趟裡 9 趟跟剛查過的 Bright Data／SerpAPI
  差 0.1% 以內，另一趟 KHH-OKA 5,114 vs 一小時前 5,514，是那趟本來就在兩個價格間跳。第一輪連續送錯
  設定之後有幾次 0 秒斷線，所以斷線等 3 秒重試一次。
- **接入**：`zenrows_flights.GapSweeper`，每輪最多 1 頁（每天約 14 頁），八條線一起比，先補「差一兩趟就到
  10 趟」的段落，同一段裡先挑沒查過的出發日、再挑虎航官網最便宜的。用正式資料模擬（假設都查到直飛）：
  缺口第一天 433 → 335 天、第三天 213、約 8 天補完；先補最缺的寫法要到第四天才開始見效，所以不用。
  log 的 `gap_days` 是還缺幾天，用來看有沒有真的變少。

### 各來源的分工（2026-12-24 核對，近 7 天實測）

| 來源 | 多久一次 | 每天用量 | 查什麼 | 航線 |
|---|---|---|---|---|
| Aviasales 快取 | 每小時 | 1,920 次（免費不限） | 近期搜尋過的快取估價，不是實價；CTS／FUK／NGO 幾乎是空的 | 八條 |
| 虎航官網日曆 | 每小時 | 48 次（免費不限） | 單程未稅價，只當「先查哪天」的線索 | 八條 |
| 捷星官網（12/25 起） | 每小時 | 192 次（免費不限） | 單程含稅價，跟虎航合起來當線索 | KHH-NRT／OKA、TPE-NRT／KIX |
| Bright Data | 每小時 | 144 頁、成功約 76% | 約 18% 用在警報發出前的驗證，其餘巡檢：虎航／Picker 線索 → 快取最便宜 → 固定日期 | 八條輪流 |
| ZenRows（新） | 每小時最多 1 頁 | 約 14 頁、實測全部成功 | 同期查過最少的出發日 | 八條一起比 |
| ScrapingAnt | 每小時最多 2 頁 | 約 30 頁、成功約兩成 | 跟 Bright Data 同一套線索，固定日期錯開 2 天 | CTS／FUK／NGO／OKA |
| ChocoData | 每天試 1 頁 | 0（一次性額度 12/16 用完） | — | 同上 |
| google-flights2 | 需要時 | 1–4 次（12/25 起驗證一則要 2 次） | 警報的第二驗證；每週抓 Google 日曆當線索（Picker） | 全部；線索只抓 OKA／FUK／NGO |
| SerpAPI | 每天排程一次 | 約 4–6 次 | 3 條線輪流查 1.5–10 個月後，其餘驗證警報 | 八條輪流 |
| Scrape.do | 每天排程一次 | 上限 3 次，實際不到 1 次 | 看板「特別便宜」的日子；3 天內已有實價就不查 | 看便宜日 |

- **幾乎沒有重複**：近 7 天 930 筆實價，同一趟 24 小時內被兩家查到的只有 2 筆。
- **常重查同一批日子（多半是 Bright Data）**：近 14 天有 690 次是隔一天就重查同一趟，61% 價格沒變、9% 降 5% 以上；
  隔 1.6–3 天重查，降 5% 以上的是 19%。改成隔兩天再查，可以多查一些新的日子——另案提案。
- **沒用滿的額度**：SerpAPI 每月 250 次、實際約 140–180 次；Scrape.do 每月 100 次、12 月到 24 日用了 27 次
  （多數便宜日已經有實價，不需要再查）。

## 2026-12-25 捷星官網：跟虎航合起來當巡檢線索

**為什麼**：用新規則重播 12/11–12/24，41 則通知有 7 則是捷星，但巡檢只有虎航的官網線索，捷星的便宜日全靠碰運氣。
虎航那邊已經快查滿了：官網推算便宜的日子只剩 7 天，兩週內沒查過的 4 天。加抓頁面的額度幫助不大，缺的是
「該查哪一天」。

**實測**（12/24，GitHub Actions，不用金鑰，探測已刪除）：

- 捷星官網的票價快取（farecache）一次請求最遠試到 180 天、約 0.5 秒，所以每輪 8 個請求就能更新四條線的去回，
  不必存資料庫。前一次探測看到的 HTTP 409 不是限速：OKA→KHH 四月以後沒有班表，那段時間一律回 409。
- 價格含稅。日本出發的是日幣，以 0.205 換算後，近 3 天 37 趟捷星的 Google 實價是官網去回加總的 1.04 倍
  （10–90%：0.95–1.08），比虎航準。虎航的實價比官網去回加總多 2,300–2,800（各線中位數；只看近 9 天）。
- 當天就看到幾趟估價在通知門檻內、但從沒查過的：KHH-OKA 02/10–02/17 估 6,077（門檻 6,114）、KHH-NRT
  02/16–02/24 估 8,958（門檻 9,375）、TPE-NRT 03/14–03/24 估 7,713（門檻 7,800）。

**實作**：`jetstar_calendar.py` 抓價；`official_fares.py` 把兩家換成同一把尺（虎航每段＋1,250、捷星 ×1.04）、同一天
取便宜的那家，再挑去回加總最便宜的日子（原本在 `tigerair_calendar`，整個搬過來）。去程和回程可以是不同家，
Google 也會這樣組。Bright Data 每條線排 6 個（原本 4 個），冷門線巡檢 12 個；估價超過門檻 ×1.25 再放寬 15% 的
不挑。ZenRows 補資料時也用合併後的票價挑日子。

價格語意不變：官網價不進價格資料、不顯示、不發警報，查到 Google 直飛實價才算數。
