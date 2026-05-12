# Real Search Travel Planner

這個專案是一個 `FastAPI + HTML/JavaScript` 的旅遊規劃範例，會同時產生兩種結果：

- `singlePlan`：單一路徑規劃
- `multiPlan`：多階段、多角色分工規劃

兩種結果都會回傳給前端，方便直接比較規劃策略差異。

## 專案結構

```text
baseline/
|-- app.py
|-- single_planner.py
|-- multi_planner.py
|-- search_providers.py
|-- index.html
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

## 分層說明

- [app.py](/C:/Users/zoech/Downloads/baseline/app.py)
  API 入口，負責接 request、呼叫 single / multi planner、回傳合併結果。
- [single_planner.py](/C:/Users/zoech/Downloads/baseline/single_planner.py)
  單 agent 高階入口，適合之後接單一路徑的 LLM 或 prompt 流程。
- [multi_planner.py](/C:/Users/zoech/Downloads/baseline/multi_planner.py)
  多 agent 高階入口，適合之後接多角色、多階段的 LLM 或 agent 流程。
- [travel_planner/planner_service.py](/C:/Users/zoech/Downloads/baseline/travel_planner/planner_service.py)
  single / multi 的主要 orchestration 邏輯。
- [travel_planner/place_selection.py](/C:/Users/zoech/Downloads/baseline/travel_planner/place_selection.py)
  搜尋結果去重、排序、挑選候選地點。
- [travel_planner/itinerary_builder.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_builder.py)
  行程分日、交通解析、修復不合理行程。
- [travel_planner/itinerary_validator.py](/C:/Users/zoech/Downloads/baseline/travel_planner/itinerary_validator.py)
  檢查重複景點、過長移動、fallback 交通與折返路線。
- [travel_planner/plan_comparison.py](/C:/Users/zoech/Downloads/baseline/travel_planner/plan_comparison.py)
  比較 single / multi 的證據量、活動密度、警告數等差異。
- [search_providers.py](/C:/Users/zoech/Downloads/baseline/search_providers.py)
  外部搜尋、地點、路線 API 的 adapter。

## 執行需求

- Python 3.9+
- `.env` 中的 API keys

## 安裝

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 環境變數

建立 `.env`：

```env
OPENAI_API_KEY=your_openai_api_key
SERPAPI_API_KEY=your_serpapi_api_key
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
```

- `OPENAI_API_KEY`
  目前可保留給之後串接 LLM 用。
- `SERPAPI_API_KEY`
  用於網頁搜尋摘要。
- `GOOGLE_MAPS_API_KEY`
  用於 `Places API (New)` 與 `Routes API`。

## 啟動

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

啟動後可開啟：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## 測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## API

### `GET /api/health`

確認服務是否存活。

### `POST /api/plan`

回傳：

- `singlePlan`
- `multiPlan`
- `comparisonSummary`
- `searchMeta`

## 目前的精簡方向

這個版本已經移除舊的相容層檔案，保留：

- `single_planner.py`
- `multi_planner.py`
- `travel_planner/`

這樣之後如果要把 LLM 規劃能力接進來，可以直接在 `single_planner.py` 和 `multi_planner.py` 擴充，不需要把 LLM 流程混進底層排程模組。
