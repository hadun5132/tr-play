# AI Travel Planner

這是一個以 `FastAPI` 為後端、單一 `HTML` 頁面為前端的旅遊規劃專案。  
系統會根據使用者輸入的出發地、目的地、日期、旅遊風格與必去 / 必吃偏好，產出：

- `singlePlan`：推薦方案
- `multiPlan`：備選方案
- `comparisonSummary`：兩個方案在時間、地點、動線與節奏上的差異比較
- `searchMeta`：規劃過程中使用到的 provider、fallback 與 trace 資訊

目前系統的核心設計重點是：

- 以時間、地點與動線合理性為主
- 每天至少安排午餐與晚餐
- 優先避免過晚回住宿、跨區亂跳與過度緊湊
- 跨國或長距離移動遇到地面路線不可解時，改以 `flight_provider_required` 保留待確認航段

## 主要功能

- 單頁式旅遊規劃介面
- 單方案 / 備選方案切換
- 每日行程時間軸
- 住宿與交通建議
- 美食地圖與分類篩選
- 比較圖表
- Provider 健康檢查與 debug endpoint

## 技術架構

### 前端

- 單一檔案：[index.html](/C:/Users/zoech/Downloads/baseline/index.html)
- 使用 Tailwind CSS
- 使用原生 JavaScript
- 使用 Chart.js 呈現比較圖

### 後端

- API 入口：[app.py](/C:/Users/zoech/Downloads/baseline/app.py)
- Web server：FastAPI + Uvicorn
- 規劃主流程：
  - [single_planner.py](/C:/Users/zoech/Downloads/baseline/single_planner.py)
  - [multi_planner.py](/C:/Users/zoech/Downloads/baseline/multi_planner.py)
- 核心 orchestrator：
  - [travel_planner/planner_service.py](/C:/Users/zoech/Downloads/baseline/travel_planner/planner_service.py)

### 規劃模組

- 資料模型與 trace session：
  - [travel_planner/planning_models.py](/C:/Users/zoech/Downloads/baseline/travel_planner/planning_models.py)
- 地點搜尋、去重與候選選擇：
  - [travel_planner/place_selection.py](/C:/Users/zoech/Downloads/baseline/travel_planner/place_selection.py)
- 每日行程建立與 repair：
  - [travel_planner/itinerary_builder.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_builder.py)
- 行程驗證：
  - [travel_planner/itinerary_validator.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_validator.py)
- 方案比較：
  - [travel_planner/plan_comparison.py](/C:/Users/zoech/Downloads/baseline/travel_planner/plan_comparison.py)

### 外部 Provider

- `OpenAI`
  - 用於 planning brief、strategy 與雙模型討論
- `SerpAPI`
  - 用於補充住宿 / 景點 / 餐廳的網頁摘要
- `Google Maps Places`
  - 用於查地點、餐廳、住宿與交通錨點
- `Google Routes`
  - 用於地點之間的時間與距離估算

## API 一覽

### `GET /api/health`

回傳 API 是否活著。

範例回應：

```json
{
  "status": "ok",
  "mode": "ai-core-planner"
}
```

### `GET /api/debug/providers`

直接測試目前 server 讀到的三把 key 是否可用。

會實際送出最小請求到：

- OpenAI
- SerpAPI
- Google Maps Places

範例回應：

```json
{
  "providers": {
    "openai": { "ok": true, "status": 200, "message": "models=128" },
    "serpapi": { "ok": true, "status": 200, "message": "organic_results=9" },
    "googleMaps": { "ok": true, "status": 200, "message": "places=1" }
  }
}
```

### `POST /api/plan`

送出旅遊需求，回傳完整規劃結果。

最小 request 範例：

```json
{
  "origin": "台北",
  "destination": "東京",
  "tripDays": 5
}
```

常用欄位：

- `origin`
- `destination`
- `tripDays`
- `travelDates`
- `companions`
- `transportNeeds`
- `stayNeeds`
- `mustVisit`
- `mustEat`
- `travelStyle`
- `pacePreference`

回傳重點欄位：

- `singlePlan`
- `multiPlan`
- `comparisonSummary`
- `searchMeta`

## 環境變數

請建立 `.env`：

```env
OPENAI_API_KEY=your_openai_api_key
SERPAPI_API_KEY=your_serpapi_api_key
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
```

說明：

- `OPENAI_API_KEY`
  - 用於 planning brief、strategy 與多模型討論
- `SERPAPI_API_KEY`
  - 用於網頁搜尋摘要補充
- `GOOGLE_MAPS_API_KEY`
  - 用於 Places 與 Routes

## 執行方式

完整安裝與建置流程請看：

- [BUILD_GUIDE.md](/C:/Users/zoech/Downloads/baseline/BUILD_GUIDE.md)

快速啟動：

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

開啟：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## 測試

全部測試：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

只測 API：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_app -v
```

只測核心規劃：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_planner_core -v
```

## Fallback 行為

當某些 provider 無法使用時，系統目前的策略是：

### OpenAI 失敗

- 改用內建 `PlanningBrief` fallback
- 改用內建 `StrategyGuidance` fallback
- 多方案討論改用內建 discussion rounds

也就是說，系統還能排，但會比較偏規則引擎，不會那麼像真正的 LLM 客製規劃。

### SerpAPI 失敗

- 只影響網頁摘要補充
- 不會直接中止整個規劃流程

### Google Routes `no_results`

- 單點之間無路線時，該段會被視為 unavailable 或採用其他 fallback mode
- 跨國 / 長距離移動若無法用地面交通計算，會改成 `flight_provider_required`
- 不再因為跨國 `no_results` 直接把整個規劃 API 打成 `422`

## Trace 與除錯

每次規劃都會寫入 trace 檔，方便追查：

- `test_runs/*.jsonl`

trace 會記錄：

- session 開始 / 結束
- provider 成功與失敗
- strategy / brief / discussion
- 行程驗證結果
- repair 記錄

如果你看到畫面上有錯誤，但不確定是不是致命錯，請先確認：

1. `/api/debug/providers`
2. 最新 `test_runs/*.jsonl`
3. `searchMeta.errors`

## 已知注意事項

- `8000` 若已被舊 server 佔用，新的程式碼可能不會立即生效，這時請重啟 server
- `SerpAPI` 與 `OpenAI` 的 provider 錯誤可能是非致命 fallback 錯誤，不一定代表整個規劃失敗
- 目前部分舊檔與歷史輸出仍有編碼污染，之後應再做一次全文字清理

## 專案結構

```text
baseline/
|-- app.py
|-- index.html
|-- single_planner.py
|-- multi_planner.py
|-- search_providers.py
|-- README.md
|-- BUILD_GUIDE.md
|-- PROJECT_DETAILED_INTRO.md
|-- tests/
|   |-- test_app.py
|   |-- test_planner_core.py
|   `-- test_search_providers.py
`-- travel_planner/
    |-- __init__.py
    |-- itinerary_builder.py
    |-- itinerary_validator.py
    |-- place_selection.py
    |-- plan_comparison.py
    |-- planner_service.py
    `-- planning_models.py
```
