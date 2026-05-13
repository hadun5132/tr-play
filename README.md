# 旅程編排室

以 `FastAPI + 單一 HTML` 建成的旅遊規劃工具。系統會先產出推薦方案，再生成一個經過雙模型討論的備選方案，最後只從時間、地點與動線三個角度幫你比較差異。

目前版本的重點是：
- 不再計算預算與花費，專注在行程合理性。
- 每天至少安排午餐與晚餐。
- 備選方案會更積極修正太滿、太趕、太晚回住宿的問題。
- 美食地圖至少整理 15 間餐廳，並支援分類篩選。

## 快速開始

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

啟動後開啟：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## 必要環境變數

在專案根目錄建立 `.env`：

```env
OPENAI_API_KEY=your_openai_api_key
SERPAPI_API_KEY=your_serpapi_api_key
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
```

- `OPENAI_API_KEY`
  用於行程摘要、策略生成與備選方案討論。
- `SERPAPI_API_KEY`
  用於補充住宿、景點、餐廳的網頁摘要。
- `GOOGLE_MAPS_API_KEY`
  用於 Places 與 Routes，提供地點與交通時間資料。

## 使用方式

1. 在首頁輸入出發地、目的地、日期、風格、交通偏好、必去與必吃。
2. 系統會自動換算旅遊天數。
3. 送出後會看到：
   - 推薦方案
   - 備選方案
   - 差異比較
4. 每個方案都包含：
   - 行程總覽
   - 交通住宿
   - 每日時間軸
   - 美食地圖
   - 行前準備

## 專案結構

```text
baseline/
|-- app.py
|-- index.html
|-- single_planner.py
|-- multi_planner.py
|-- search_providers.py
|-- travel_planner/
|   |-- __init__.py
|   |-- planning_models.py
|   |-- place_selection.py
|   |-- itinerary_builder.py
|   |-- itinerary_validator.py
|   |-- plan_comparison.py
|   `-- planner_service.py
|-- tests/
|   |-- test_app.py
|   |-- test_planner_core.py
|   `-- test_search_providers.py
`-- README.md
```

## 核心模組

- [app.py](/C:/Users/zoech/Downloads/baseline/app.py)
  API 入口，整合單方案、多方案與比較結果。
- [index.html](/C:/Users/zoech/Downloads/baseline/index.html)
  單一前端檔案，使用 Tailwind CSS、原生 JavaScript 與 Chart.js。
- [travel_planner/planner_service.py](/C:/Users/zoech/Downloads/baseline/travel_planner/planner_service.py)
  旅遊規劃 orchestration，負責 single / multi 兩條主流程。
- [travel_planner/itinerary_builder.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_builder.py)
  負責把景點與餐食分散到每天，控制每天的密度、午晚餐與回住宿時間。
- [travel_planner/itinerary_validator.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_validator.py)
  負責檢查太晚、太遠、太散、太滿等問題。
- [travel_planner/place_selection.py](/C:/Users/zoech/Downloads/baseline/travel_planner/place_selection.py)
  負責住宿、景點與餐廳候選資料的搜尋、去重與排序。
- [travel_planner/plan_comparison.py](/C:/Users/zoech/Downloads/baseline/travel_planner/plan_comparison.py)
  負責把推薦方案與備選方案轉成可比較的摘要資料。

## API

### `GET /api/health`

回傳服務狀態。

### `POST /api/plan`

回傳四個主要欄位：

- `singlePlan`
- `multiPlan`
- `comparisonSummary`
- `searchMeta`

其中 `searchMeta` 仍保留 trace 檔路徑，方便開發者從檔案檢查規劃過程，但不會直接顯示在前端。

## 測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 開發說明

- 這個專案前端固定使用單一 HTML 檔。
- 互動邏輯使用原生 JavaScript。
- 圖表使用 Chart.js。
- 行程規劃只看時間、地點與動線，不再把金額作為核心約束。
- 開發者追查規劃過程時，請直接查看 `traceFile` 指向的 `.jsonl` 檔案。
