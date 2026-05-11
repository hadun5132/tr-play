# Real Search Travel Planner

這是一個用 `FastAPI + HTML/JavaScript` 做的旅遊規劃專案，會整合搜尋結果與行程整理邏輯，產生旅遊規劃資料供前端展示。

## 環境需求

- Python 3.9+
- 建議使用虛擬環境

## 安裝方式

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 環境變數設定

專案不再提供 `.env.example`。

請在專案根目錄自行建立 `.env`，內容至少包含：

```env
OPENAI_API_KEY=your_openai_api_key
SERPAPI_API_KEY=your_serpapi_api_key
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
```

說明：

- `OPENAI_API_KEY`：OpenAI API 金鑰
- `SERPAPI_API_KEY`：SerpAPI 金鑰
- `GOOGLE_MAPS_API_KEY`：Google Maps 平台金鑰，需啟用 `Places API (New)` 與 `Routes API`

`.env` 已經被 `.gitignore` 忽略，不會被提交。

## 啟動專案

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

啟動後可開啟：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## 執行測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 專案結構

```text
baseline/
|-- app.py
|-- baseline.py
|-- multi_agent_crew.py
|-- planner_core.py
|-- search_providers.py
|-- index.html
|-- requirements.txt
|-- tests/
|   |-- test_planner_core.py
|   `-- test_search_providers.py
`-- README.md
```
