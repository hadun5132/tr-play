# Real Search Travel Planner

一個以 `FastAPI + 原生 HTML/JavaScript` 建成的旅遊規劃原型。  
這個版本的重點不是產出漂亮的假資料，而是：

- 先查真實外部資料
- 再產出單代理與多代理行程
- 回傳可追溯的來源資訊
- 搜尋失敗時直接報錯，不回退成 mock itinerary

目前系統已可實際呼叫：

- `Google Places API (New)`
- `Google Routes API`
- `SerpAPI`

並輸出：

- `singlePlan`
- `multiPlan`
- `comparisonSummary`
- `searchMeta`

---

## 1. 專案目標

這個專案用來比較兩種旅遊規劃方式：

- `singlePlan`
  - 單一路徑規劃
  - 偏保守、易讀
  - 用同一套真實資料做單次整合

- `multiPlan`
  - 多 agent 分工搜尋後再由 coordinator 統整
  - 目前分工為住宿、景點、餐飲、交通、總控協調
  - 會保留 `agentReports`

---

## 2. 技術環境

### 後端

- Python 3.9+
- FastAPI
- Uvicorn
- Pydantic
- python-dotenv

### 前端

- 單頁 `index.html`
- 原生 JavaScript
- Tailwind CSS（CDN）
- Chart.js（CDN）

### 外部資料來源

- Google Places API (New)
- Google Routes API
- SerpAPI

### 目前安裝的套件

見 [requirements.txt](/C:/Users/zoech/Downloads/baseline/requirements.txt)：

- `fastapi==0.115.0`
- `uvicorn==0.30.6`
- `python-dotenv==1.2.1`
- `langchain-openai==0.0.2.post1`
- `langchain-core==0.1.53`
- `crewai==0.1.32`

說明：

- `langchain-openai` / `langchain-core` 目前不是主流程必要依賴。
- `crewai` 目前也不是直接拿來執行 orchestration；多 agent 邏輯目前是自建 orchestration。

---

## 3. 專案結構

```text
baseline/
├─ app.py
├─ baseline.py
├─ multi_agent_crew.py
├─ planner_core.py
├─ search_providers.py
├─ index.html
├─ requirements.txt
├─ .env.example
├─ tests/
│  ├─ test_planner_core.py
│  └─ test_search_providers.py
└─ README.md
```

### 主要檔案說明

- [app.py](/C:/Users/zoech/Downloads/baseline/app.py)
  - FastAPI 入口
  - 定義 `TravelRequest`
  - 提供 `/api/health` 與 `/api/plan`

- [baseline.py](/C:/Users/zoech/Downloads/baseline/baseline.py)
  - 單代理規劃入口

- [multi_agent_crew.py](/C:/Users/zoech/Downloads/baseline/multi_agent_crew.py)
  - 多代理規劃入口

- [planner_core.py](/C:/Users/zoech/Downloads/baseline/planner_core.py)
  - 核心規劃邏輯
  - provider 查詢整合
  - itinerary 組裝
  - comparison summary

- [search_providers.py](/C:/Users/zoech/Downloads/baseline/search_providers.py)
  - SerpAPI / Google Places / Google Routes provider 封裝

- [index.html](/C:/Users/zoech/Downloads/baseline/index.html)
  - 前端表單與結果頁

---

## 4. 使用者指南

### 4.1 功能概念

使用者送出旅遊需求後，系統會依序執行：

1. 搜尋真實候選地點
2. 單代理規劃
3. 多代理分工規劃
4. 產出比較結果
5. 附上來源與 provider 狀態

### 4.2 畫面會看到什麼

- 單代理方案
- 多代理方案
- 比較圖表
- 各地點來源
- 多 agent 報告
- 失敗時的錯誤訊息與 `searchMeta`

### 4.3 目前已知使用限制

- 若 `Google Places` / `Google Routes` / `SerpAPI` 任一服務失敗，資料品質會受影響。
- 某些地點的 `TRANSIT` 路線可能查不到，但系統會嘗試退回 `DRIVE` 或 `WALK`。
- 行程已比最初版本合理很多，但還不是完整的最佳化排程器。
- 1 天且限制很少的案例，單代理與多代理仍可能部分相似。

---

## 5. 安裝與啟動

### 5.1 建立虛擬環境

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 5.2 安裝依賴

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 5.3 設定環境變數

請先複製 [.env.example](/C:/Users/zoech/Downloads/baseline/.env.example) 成 `.env`，並填入：

```env
OPENAI_API_KEY=
SERPAPI_API_KEY=your_serpapi_key
GOOGLE_MAPS_API_KEY=your_google_maps_key
```

說明：

- `SERPAPI_API_KEY`：公開搜尋摘要使用
- `GOOGLE_MAPS_API_KEY`：同時提供 Places 與 Routes
- `OPENAI_API_KEY`：目前不是主流程必要條件，可留空

### 5.4 Google Cloud 要啟用的 API

至少要確認以下 API 已啟用：

- `Places API (New)`
- `Routes API`

如果 key 有設，但回傳 `403 PERMISSION_DENIED`，通常是 API 沒開或 key 權限受限。

### 5.5 啟動後端

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

啟動後打開：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

---

## 6. API 使用方式

### `GET /api/health`

用途：

- 檢查服務是否正常啟動

範例回應：

```json
{
  "status": "ok",
  "mode": "real-search"
}
```

### `POST /api/plan`

用途：

- 產生單代理與多代理行程

### 請求欄位

| 欄位 | 型別 | 說明 |
|---|---|---|
| `origin` | string | 出發地 |
| `destination` | string | 目的地 |
| `tripDays` | int | 旅遊天數，1-14 |
| `travelDates` | string | 旅遊日期字串 |
| `adultCount` | int | 成人數 |
| `childCount` | int | 孩童數 |
| `companionNote` | string | 同行補充 |
| `transportNeeds` | string | 交通偏好 |
| `routeNeeds` | string | 動線需求 |
| `stayNeeds` | string | 住宿需求 |
| `mustVisit` | string | 必去景點，可逗號分隔 |
| `mustEat` | string | 必吃內容，可逗號分隔 |
| `budget` | int | 預算 |
| `travelStyle` | string | 旅遊風格 |
| `language` | string | 查詢語言 |
| `currency` | string | 幣別 |
| `pacePreference` | string | `balanced` / `slow` / `dense` |

### 請求範例

```json
{
  "origin": "Taipei",
  "destination": "Kyoto",
  "tripDays": 2,
  "travelDates": "2026-07-12 ~ 2026-07-13",
  "adultCount": 2,
  "childCount": 0,
  "companionNote": "",
  "transportNeeds": "Prefer transit",
  "routeNeeds": "Keep it compact",
  "stayNeeds": "Near station",
  "mustVisit": "Kiyomizu-dera, Fushimi Inari",
  "mustEat": "Ramen, Matcha dessert",
  "budget": 24000,
  "travelStyle": "Slow travel",
  "language": "zh-TW",
  "currency": "TWD",
  "pacePreference": "balanced"
}
```

### 成功回應

```json
{
  "singlePlan": {},
  "multiPlan": {},
  "comparisonSummary": {},
  "searchMeta": {}
}
```

### 失敗回應

```json
{
  "error": {
    "code": "missing_config",
    "message": "缺少必要環境變數：SERPAPI_API_KEY"
  },
  "searchMeta": {}
}
```

常見 `error.code`：

- `missing_config`
- `provider_error`
- `no_results`
- `rate_limited`

---

## 7. 回傳資料說明

### `singlePlan`

包含：

- `overview`
- `transportComparison`
- `lodging`
- `days`
- `foodMap`
- `checklist`
- `agentReports`
- `sourceEvidence`

### `multiPlan`

與 `singlePlan` 結構相同，但會額外強調：

- 多 agent 查詢結果
- `agentReports`
- coordinator 選擇原因

### `comparisonSummary`

目前比較項目包括：

- `sourceCoverageDiff`
- `activityDensityDiff`
- `budgetDiff`
- `transportWarningDiff`
- `dailyHighlights`
- `summaryCards`

### `searchMeta`

用來追蹤 provider 執行情況：

- `queriedAt`
- `sourcesUsed`
- `providerStatus`
- `errors`
- `plans.single`
- `plans.multi`

---

## 8. 多 Agent 設計

目前多代理流程由 [planner_core.py](/C:/Users/zoech/Downloads/baseline/planner_core.py) 內的自建 orchestration 執行。

### 角色

- `lodging_agent`
  - 搜尋住宿候選
  - 評估與核心景點的相對位置

- `attraction_agent`
  - 搜尋景點候選
  - 保留必去點，並加入補充型景點查詢

- `food_agent`
  - 搜尋餐廳候選
  - 保留必吃條件，並加入補充型餐飲查詢

- `transport_agent`
  - 計算主要 anchor 間的交通比較
  - 記錄不可用 mode

- `coordinator_agent`
  - 依據距離、候選集中度與排程需求整合
  - 產出最終 `days`

### 現況說明

這個多 agent 系統已經不是只有換 prompt，但也還不是完整的 search + optimization engine。  
它目前是：

- 真實查資料
- 真實分工
- 真實整合

但仍保留一些 heuristic 選點規則，而不是全局最佳化。

---

## 9. 開發者指南

### 9.1 後端流程

`/api/plan` 流程大致如下：

1. `TravelRequest` 驗證輸入
2. `generate_single_plan()`
3. `generate_multi_plan()`
4. `build_comparison_summary()`
5. `merge_search_meta()`
6. 回傳完整 payload

### 9.2 Provider 封裝

[search_providers.py](/C:/Users/zoech/Downloads/baseline/search_providers.py) 封裝：

- `SerpApiWebSearchProvider`
- `GooglePlacesProvider`
- `GoogleRoutesProvider`
- `ProviderRegistry`

如果你要替換 provider，優先從這裡著手。

### 9.3 核心規劃邏輯

[planner_core.py](/C:/Users/zoech/Downloads/baseline/planner_core.py) 目前負責：

- request profile 正規化
- 真實 place 搜尋
- 公開搜尋補摘要
- route fallback
- itinerary 組裝
- multi-agent 排序策略
- comparison summary

### 9.4 前端頁面

[index.html](/C:/Users/zoech/Downloads/baseline/index.html) 是單檔前端，包含：

- 表單
- loading state
- 錯誤顯示
- 單/多代理結果頁
- comparison 視圖
- source/provider 視圖

如果要換框架，例如 React/Vue，建議先保留 API response shape，再逐步替換畫面。

---

## 10. 如何調整系統

### 想調整搜尋關鍵字

看 [planner_core.py](/C:/Users/zoech/Downloads/baseline/planner_core.py)：

- `scoped_queries()`
- `run_attraction_agent()`
- `run_food_agent()`
- `single_agent_plan()`

### 想調整多代理差異

看：

- `choose_multi_lodging()`
- `choose_multi_attractions()`
- `choose_multi_foods()`
- `run_coordinator_agent()`

### 想調整行程排法

看：

- `build_itinerary_days()`
- `pop_nearest_place()`
- `safe_route()`

### 想調整錯誤策略

看：

- `build_web_summary()`
- `SearchSession.fail()`
- `app.py` 的 `PlanningFailure` handling

---

## 11. 測試方式

### 語法檢查

```powershell
.\.venv\Scripts\python.exe -m py_compile app.py baseline.py multi_agent_crew.py planner_core.py search_providers.py
```

### 單元測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### 最小 live 測試

可以用 `FastAPI TestClient` 送最小案例：

```powershell
.\.venv\Scripts\python.exe -c "import json; from fastapi.testclient import TestClient; from app import app; client=TestClient(app); payload={'origin':'Taipei','destination':'Kyoto','tripDays':1,'travelDates':'2026-07-12 ~ 2026-07-12','adultCount':2,'childCount':0,'companionNote':'','transportNeeds':'Prefer transit','routeNeeds':'Keep it compact','stayNeeds':'Near station','mustVisit':'Kiyomizu-dera','mustEat':'Ramen','budget':12000,'travelStyle':'Slow travel','language':'zh-TW','currency':'TWD','pacePreference':'balanced'}; response=client.post('/api/plan', json=payload); print(response.status_code); print(json.dumps(response.json(), ensure_ascii=True)[:4000])"
```

---

## 12. 已知問題

這份 README 以目前實作現況為準，下面幾點是現在仍然存在的限制：

- 單代理與多代理已能分化，但在限制很少的小案例裡仍可能相似。
- itinerary 已改成 route-aware 選點，但還不是完整最佳化排程。
- `Google Routes` 對部分 `TRANSIT` 路段可能回 `no_results`。
- `searchMeta.errors` 目前會保留 fallback 過程中的 provider 錯誤紀錄，這是設計上刻意保留的除錯資訊。
- `langchain-openai` 與 `crewai` 已安裝，但目前主流程沒有真正依賴它們。

---

## 13. 建議下一步

如果要繼續把這個原型拉到更可用，我會建議優先做：

1. itinerary 最佳化
2. provider 結果快取
3. `searchMeta.errors` 分級
4. 多代理策略進一步拉開
5. 將前端拆成模組化架構

---

## 14. 授權與安全提醒

- 請不要把真實 API key 提交到版本控制。
- `.env` 已在 `.gitignore` 中排除，但仍建議用更安全的 secret 管理方式。
- 若要公開部署，請額外處理：
  - request rate limit
  - API key 保護
  - CORS 策略
  - provider 成本控管
