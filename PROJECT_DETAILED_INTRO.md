# 專案詳細介紹

## 1. 專案是做什麼的

這是一個以 `FastAPI` 為後端、`index.html` 為前端頁面的旅遊行程規劃系統。  
使用者輸入出發地、目的地、天數、旅遊日期、同行者、必去景點、必吃食物、住宿需求、交通偏好等資訊後，系統會同時產生兩份規劃結果：

- `singlePlan`：單一路徑規劃
- `multiPlan`：多代理協作式規劃

最後 API 會一次回傳：

- `singlePlan`
- `multiPlan`
- `comparisonSummary`
- `searchMeta`

也就是說，這個專案不是只產生一份行程，而是同時產出「基準版」與「協調優化版」，再額外提供比較摘要。

---

## 2. 專案整體架構

### 前後端入口

- `app.py`
  - 定義 FastAPI API
  - 接收前端送來的旅遊需求
  - 同時呼叫單規劃與多規劃流程
  - 合併搜尋與執行過程的 metadata

- `index.html`
  - 前端頁面
  - 讓使用者填資料並呼叫 `/api/plan`

### 規劃流程入口

- `single_planner.py`
  - 單規劃模式的薄封裝
  - 實際邏輯進到 `travel_planner.single_agent_plan`

- `multi_planner.py`
  - 多規劃模式的薄封裝
  - 實際邏輯進到 `travel_planner.multi_agent_plan`

### 核心模組

- `travel_planner/planner_service.py`
  - 整個規劃流程的總協調中心
  - 包含 single / multi 兩種主流程

- `travel_planner/planning_models.py`
  - 定義資料模型、請求轉換、時間處理、trace session

- `travel_planner/place_selection.py`
  - 搜尋候選地點、去重、排序、挑選住宿 / 景點 / 美食

- `travel_planner/itinerary_builder.py`
  - 把候選地點排成每天的行程
  - 計算路線、交通時間、用餐安排、回住宿點

- `travel_planner/itinerary_validator.py`
  - 驗證行程是否合理
  - 檢查過遠、過晚、重複、太散、太滿等問題

- `travel_planner/plan_comparison.py`
  - 比較 single 與 multi 的結果

- `search_providers.py`
  - 串接外部資料來源
  - 包含 Google Places、Google Routes、SerpAPI、OpenAI Strategy Provider

---

## 3. API 與資料流

### 3.1 對外 API

主要 API 是：

- `GET /api/health`
- `POST /api/plan`

`POST /api/plan` 會接收 `TravelRequest`，欄位包含：

- `origin`
- `destination`
- `tripDays`
- `travelDates`
- `companions`
- `adultCount`
- `childCount`
- `companionNote`
- `transportNeeds`
- `routeNeeds`
- `stayNeeds`
- `mustVisit`
- `mustEat`
- `travelStyle`
- `language`
- `currency`
- `pacePreference`

### 3.2 主流程

`app.py` 的 `/api/plan` 邏輯可以概括成：

1. 接收使用者輸入
2. 建立 `ProviderRegistry`
3. 執行 `generate_single_plan`
4. 執行 `generate_multi_plan`
5. 用 `build_comparison_summary` 比較兩份行程
6. 用 `merge_search_meta` 合併兩邊的執行資訊
7. 回傳完整結果

所以 single 與 multi 是「同一次請求內一起執行」，不是二選一。

---

## 4. 外部資料來源怎麼接

專案依賴 `search_providers.py` 裡的 `ProviderRegistry`，內含四種 provider：

- `SerpApiWebSearchProvider`
  - 拿網頁搜尋摘要
  - 補充住宿、景點、餐廳的文字理由

- `GooglePlacesProvider`
  - 搜尋地點候選
  - 取得名稱、地址、評分、地圖網址、座標、分類等

- `GoogleRoutesProvider`
  - 計算兩點之間的交通方式、時間、距離
  - 支援 `TRANSIT`、`DRIVE`、`WALK`

- `OpenAIStrategyProvider`
  - 可選用的 LLM 策略層
  - 負責：
    - 產生規劃 brief
    - 產生搜尋策略
    - 在 multi 模式模擬討論替代方案

### 必要環境變數

- `SERPAPI_API_KEY`
- `GOOGLE_MAPS_API_KEY`
- `OPENAI_API_KEY`（可選，但有的話會啟用更完整的 LLM 策略）

其中：

- Google Places / Routes 幾乎是核心依賴
- OpenAI 失敗時系統仍可 fallback
- SerpAPI 主要拿補充摘要，不一定會阻斷整體規劃

---

## 5. 輸入資料如何轉成內部模型

`planning_models.py` 的 `build_request_profile()` 會把原始 request 轉成 `PlanningProfile`。

這一步做了幾件重要的事：

- 將 `mustVisit`、`mustEat` 用分隔符拆成陣列
- 把 `adultCount`、`childCount`、`companionNote` 整理成 `companions`
- 補齊預設語系、貨幣、節奏偏好

也就是說，後續流程不直接操作原始 request，而是都以 `PlanningProfile` 為中心。

---

## 6. Single 是怎麼運作的

### 6.1 核心概念

`singlePlan` 是單一路徑規劃。  
它的特色不是完全不用模組，而是「由同一條主決策線」依序完成所有決策，最後產出一份直接可用的行程。

### 6.2 流程順序

`single_agent_plan()` 大致依序做以下事情：

1. 建立 `SearchSession("single", registry)`
2. 將 request 轉成 `PlanningProfile`
3. 執行 `run_brief_agent()`
4. 執行 `run_strategy_agent()`
5. 執行 `run_lodging_agent()`
6. 執行 `run_attraction_agent()`
7. 執行 `run_food_agent()`
8. 執行 `run_intercity_transport_agent()`
9. 根據候選結果建立每日行程 `build_itinerary_days()`
10. 蒐集修正註記 `collect_revision_notes()`
11. 組裝成最終 payload `build_plan_payload()`

### 6.3 各步驟在做什麼

#### `run_brief_agent()`

先產生一個規劃摘要，內容包含：

- 旅程摘要
- 規劃風格
- 節奏
- 每晚最晚回住宿時間
- 候選搜尋提示

如果 OpenAI provider 不可用，就使用 fallback brief。

#### `run_strategy_agent()`

決定搜尋策略，例如：

- 要搜哪些主題
- 要排除哪些詞
- 住宿區域偏好
- 住宿 / 景點 / 美食 / 交通各自的搜尋關鍵字

如果 LLM 失敗，也會退回 `build_default_strategy()`。

#### `run_lodging_agent()`

做住宿搜尋與排序：

1. 根據策略建立 query
2. 呼叫 Google Places 找住宿
3. 用 `top_places()` 按評分、關鍵字等方式排序
4. 再用 SerpAPI 補充摘要
5. 用 `enrich_reason()` 把摘要拼成推薦理由

#### `run_attraction_agent()`

景點搜尋流程類似住宿，但重點在：

- 會保留 `mustVisit`
- 會從景點中挑出足夠支撐多天行程的數量

#### `run_food_agent()`

餐廳搜尋流程類似景點，但數量通常更多，因為每天可能需要午餐與晚餐。

#### `run_intercity_transport_agent()`

這一步很重要，因為它決定：

- 推薦的大交通方式
- 第一天最早可以開始玩多久後再進市區
- 最後一天最晚要幾點結束行程回程

它會：

1. 先找出發地與目的地的交通 anchor（例如 station）
2. 比較去程與回程 route
3. 選出總時間最短的大交通模式
4. 推估：
   - `firstDayAvailableStartTime`
   - `lastDayLatestDepartureTime`

如果跨城市 / 跨國路徑無法由 Google Routes 合理給出，就進入 fallback，回傳：

- `recommendedMode = flight_provider_required`
- `unresolved = true`

這代表系統知道「可能要搭飛機」，但不直接幫你完成機票層級的規劃。

### 6.4 Single 模式的本質

Single 模式比較像：

- 先定策略
- 再抓候選
- 直接排出一份合理行程

它有驗證和修補，但沒有額外引入多角色討論或二次協調層。

---

## 7. Multi 是怎麼運作的

### 7.1 核心概念

`multiPlan` 不是把 single 重新寫一次，而是在 single 的基礎思路上再多加幾層：

- 先產出 base plan 觀點
- 加入討論 / 批判 / 協調
- 再重新挑選住宿、景點、餐廳與節奏

所以 multi 模式的重點是「多階段協調」，不是單純多執行緒。

### 7.2 流程順序

`multi_agent_plan()` 大致順序如下：

1. 建立 `SearchSession("multi", registry)`
2. 建立 `PlanningProfile`
3. 跑 `run_brief_agent()`
4. 跑 `run_strategy_agent()`
5. 先呼叫一次 `single_agent_plan()` 取得 `base_plan`
6. 執行 `run_discussion_agent()`
7. 執行 `run_intercity_transport_agent()`
8. 執行住宿 / 景點 / 美食候選搜尋
9. 執行 `run_transport_agent()`
10. 執行 `run_coordinator_agent()`
11. 組裝 `build_plan_payload()`

### 7.3 關鍵差異

#### `base_plan`

Multi 模式會先拿一份 single 結果當參考底稿。  
這代表 multi 不是從零開始亂重排，而是建立在已經能工作的單一路徑規劃上。

#### `run_discussion_agent()`

這一層模擬多角色討論，至少有兩種聲音：

- `planner_llm`
  - 偏向保留旅程整體感受

- `critic_llm`
  - 偏向挑出摩擦、路線問題、節奏問題

輸出內容包含：

- `rounds`
- `alternativeStyle`
- `paceAdjustment`
- `foodEmphasis`
- `neighborhoodPreference`
- `summary`
- `rationale`

也就是 multi 模式會先決定：「是否要把旅程放慢、加強美食、調整區域偏好」。

#### `run_transport_agent()`

這一層不只看大交通，而是檢查：

- 住宿到熱門景點的路線
- 哪些路程太長
- 哪些地方可能造成體驗摩擦

它會產生：

- `routeChecks`
- `warnings`

#### `run_coordinator_agent()`

這是 multi 模式最重要的收斂器。  
它會根據：

- 討論結果
- 交通警告
- 住宿候選
- 景點候選
- 美食候選
- 節奏偏好

重新做幾件事：

1. 視情況縮減景點數量
2. 依交通時間重選住宿
3. 依住宿與路程重選景點
4. 依景點鏈重選餐廳
5. 再次建立每日 itinerary

換句話說，multi 的核心不是「多找資料」，而是「多一層協調與取捨」。

### 7.4 Multi 模式的本質

Multi 模式比較像：

- 先有基準版
- 再由不同角色討論
- 再做交通檢查
- 最後由 coordinator 重排整體方案

因此它通常比 single 更重視：

- 路線緊密度
- 住宿與景點的相對位置
- 每天節奏是否太密
- 是否需要為可行性犧牲部分景點

---

## 8. 單與多的差異總結

### singlePlan

- 以單一路徑直接完成規劃
- 流程較直
- 結果較像主推薦方案
- 比較快得到一份完整行程

### multiPlan

- 先有 base plan，再做討論與協調
- 多了批判與修正機制
- 更在意交通與節奏摩擦
- 更像「替代方案 / 優化版本」

### 一句話理解

- `singlePlan`：先找出一份可用且完整的主方案
- `multiPlan`：在主方案基礎上，再做多角色檢視與協調後的版本

---

## 9. 候選地點是怎麼挑的

`place_selection.py` 負責候選地點處理，重點有幾個：

### `search_places_for_queries()`

- 逐個 query 去 Google Places 搜尋
- 把結果合併
- 做 dedupe
- 如果其中一個 query 沒結果，不一定直接失敗
- 全部都沒有才拋 `PlanningFailure`

### `dedupe_places()`

去重有兩層：

- 先看 `placeId`
- 再看名稱正規化 + 座標近似 fingerprint

這可以避免同一地點因不同 query 被重複收進來。

### `top_places()`

排名依據大致是：

- rating
- 是否有 review summary
- 是否命中 `mustVisit` / `mustEat`
- 是否包含排除詞

### multi 模式的額外挑選

- `choose_multi_lodging()`
  - 不只看住宿評分，也看它到核心景點的平均交通時間

- `choose_multi_attractions()`
  - 同時考慮 must-visit、住宿到景點時間、景點評分

- `choose_multi_foods()`
  - 依景點鏈附近的餐廳做篩選
  - 盡量避免類型太單一

---

## 10. 每日行程是怎麼排出來的

`itinerary_builder.py` 是實際把候選點排成每天 itinerary 的地方。

### 10.1 先建立交通矩陣

`build_travel_time_matrix()` 會對住宿、景點、餐廳之間建立路線資料，之後排程就能快速取用。

### 10.2 決定每天可以放多少景點

`build_day_windows()` 會把：

- 第一天開始可玩時間
- 最後一天最晚結束時間

套進多天旅程。

`build_day_attraction_targets()` 再依每天可用時數，決定一天目標塞幾個景點。

### 10.3 分配景點到各天

`distribute_attractions_by_day()` 會：

1. 先看住宿到景點距離
2. 把景點分桶到不同天
3. 在每一桶內重新排序，盡量縮短移動成本

### 10.4 配餐

`choose_day_meals()` 會根據景點鏈，挑最近且尚未使用的午餐 / 晚餐候選。

### 10.5 產生當天 sequence

`build_day_sequence()` 的基本模板大致是：

- 兩個景點時：景點 → 午餐 → 景點 → 晚餐
- 一個景點時：午餐 → 景點 → 晚餐
- 沒景點時：午餐 → 晚餐

### 10.6 真正建立日行程

`create_day_candidate()` 會逐站計算：

- 從前一站到這一站的交通時間
- 抵達時間
- 停留時間
- 離開時間
- 若再排下去是否會超過當天結束時間

若某一段移動太長，會直接跳過該景點。  
最後如果不是住處，還會再補一段「回住宿」。

---

## 11. 驗證與修補機制

這個專案不只是排出 itinerary，還會檢查 itinerary 是否合理。

### 11.1 驗證規則

`validate_itinerary_days()` 會檢查：

- `duplicate_place`
  - 同一地點重複安排

- `long_segment`
  - 單段交通太長

- `transport_fallback`
  - 原本想搭某模式，但實際只能 fallback 成別種模式

- `backtracking_route`
  - 路線有明顯折返

- `day_too_long`
  - 當天結束太晚

- `meal_too_far`
  - 吃飯地點離前一站太遠

- `return_transport_not_reserved`
  - 最後一天玩太晚，趕不上回程時間窗

- `day_overpacked`
  - 單日塞太多站

- `day_too_scattered`
  - 單日活動範圍太散

### 11.2 修補流程

`repair_itinerary_days()` 最多會跑兩輪修補：

- 如果餐點太遠或交通不合理，嘗試換餐廳
- 如果天數太晚、太散、太滿，會刪掉最後一個景點

修補後再重新驗證，最後把 `validationIssues` 寫進每天的資料中。

這也是為什麼此專案的輸出不是「純生成文字」，而是帶有可行性檢查的結構化行程。

---

## 12. 輸出結果包含什麼

`build_plan_payload()` 會組出完整 plan，主要欄位有：

- `overview`
- `intercityTransport`
- `transportComparison`
- `lodging`
- `days`
- `foodMap`
- `checklist`
- `agentReports`
- `strategyGuidance`
- `planningBrief`
- `planRationale`
- `unresolvedItems`
- `flightSegments`
- `feasibilityChecks`
- `discussionSummary`
- `differencesFromSingle`
- `sourceEvidence`

### 幾個特別重要的欄位

#### `days`

真正的逐日行程內容，每天都包含：

- `dateLabel`
- `focus`
- `availableStartTime`
- `availableEndTime`
- `plannedEndTime`
- `totalTravelMinutes`
- `totalStayMinutes`
- `items`
- `validationIssues`

#### `agentReports`

用來描述各階段代理或模組做了什麼選擇。  
在 multi 模式中會更完整，因為會包含：

- planner / critic 類型角色
- transport agent
- coordinator agent

#### `feasibilityChecks`

用來快速判斷這份行程是否可行，例如：

- 是否有 error 級別問題
- 問題總數
- 是否涉及跨境或需另行預訂

#### `unresolvedItems`

列出系統知道還沒完全解掉的事情，例如：

- 飛機或跨境交通需人工補票
- 行程仍有待人工確認的驗證問題

---

## 13. searchMeta 與 trace 的用途

這個專案有保留完整執行脈絡，不只是回結果。

`SearchSession` 會記錄：

- `queriedAt`
- `sourcesUsed`
- `providerStatus`
- `errors`
- `runId`
- `traceFile`
- `llmUsed`
- `fallbackTriggered`
- `repairApplied`

而且每次規劃都會把事件寫進 `.jsonl` trace file。  
這對除錯很重要，因為你可以知道：

- 哪一步成功
- 哪個 provider 出錯
- 哪些 fallback 被觸發
- 最後是否進行過 repair

---

## 14. 測試反映出的設計重點

從 `tests/` 可以看出這個專案特別在意以下幾件事：

- request 轉 profile 時要正確拆分 `mustVisit` / `mustEat`
- 首日與末日時間窗要被正確套用
- 長距離不合理景點要被排除
- validator 要能抓到超時、fallback、過散等問題
- 沒有跨城市路線時，要 fallback 成 `flight_provider_required`
- trace file 必須真的被寫出來
- API response shape 要維持穩定

也就是說，這個專案的目標不是只「產生內容」，而是維持：

- 結構一致
- 規劃合理
- 問題可追蹤

---

## 15. 你可以怎麼理解這個專案

如果用一句比較工程化的方式總結，這個專案是：

> 一個把「旅遊需求輸入」轉成「可追蹤、可驗證、可比較的結構化行程輸出」的規劃系統。

它不是單純聊天式推薦，而是把流程拆成：

- 請求正規化
- 搜尋策略
- 地點搜尋
- 路線計算
- 候選排序
- 每日排程
- 驗證修補
- 多方案比較

其中：

- `singlePlan` 代表主線式規劃
- `multiPlan` 代表在主線基礎上，加入討論、批判與協調後的優化版

如果你之後要擴充這個專案，最值得優先理解的檔案順序會是：

1. `app.py`
2. `travel_planner/planner_service.py`
3. `travel_planner/place_selection.py`
4. `travel_planner/itinerary_builder.py`
5. `travel_planner/itinerary_validator.py`
6. `search_providers.py`

