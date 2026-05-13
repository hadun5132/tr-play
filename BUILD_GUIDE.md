# Build Guide

這份文件是從零開始把專案建起來的操作指南，適合：

- 新機器第一次安裝
- 專案交接
- 想確認 API key、server 與測試是否都正常的人

## 1. 前置需求

請先確認本機有：

- Python 3.9 以上
- Git
- 可連外網路

## 2. 取得專案

```powershell
git clone https://github.com/hadun5132/tr-play.git
cd tr-play
```

如果你已經在現有工作目錄裡，就直接進到專案根目錄即可。

## 3. 建立虛擬環境

```powershell
py -m venv .venv
```

啟用虛擬環境：

```powershell
.\.venv\Scripts\Activate.ps1
```

如果 PowerShell 擋腳本，可以先執行：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## 4. 安裝套件

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

目前主要依賴：

- `fastapi`
- `uvicorn`
- `python-dotenv`
- `langchain-openai`
- `langchain-core`
- `crewai`

## 5. 建立 `.env`

在專案根目錄新增 `.env`：

```env
OPENAI_API_KEY=your_openai_api_key
SERPAPI_API_KEY=your_serpapi_api_key
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
```

## 6. 驗證 API key

啟動 server 後，可以用：

- [http://127.0.0.1:8000/api/debug/providers](http://127.0.0.1:8000/api/debug/providers)

如果三把 key 都正常，理想回應會像：

```json
{
  "providers": {
    "openai": { "ok": true, "status": 200, "message": "models=128" },
    "serpapi": { "ok": true, "status": 200, "message": "organic_results=9" },
    "googleMaps": { "ok": true, "status": 200, "message": "places=1" }
  }
}
```

## 7. 啟動開發 server

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

如果要自動 reload：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

## 8. 驗證 server

健康檢查：

- [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)

首頁：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## 9. 跑測試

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

## 10. 常見問題

### `127.0.0.1:8000` 打不開

可能原因：

- server 沒啟動
- 8000 被舊程序佔用

可以先檢查：

```powershell
netstat -ano | Select-String ":8000"
```

### `/api/debug/providers` 回 404

代表你現在打到的不是最新程式碼的 server，常見原因是：

- 舊的 uvicorn 還在跑
- 你改了程式但沒有重啟 server

### OpenAI / SerpAPI 有錯但行程還是跑得出來

這可能是非致命 fallback：

- OpenAI 失敗：改用內建規則繼續排
- SerpAPI 失敗：少了網頁摘要，但核心流程仍可繼續

### 跨國行程以前會 422

現在已修正：

- `google_routes no_results` 不再直接讓整份規劃失敗
- 會改成 `flight_provider_required` 繼續排

## 11. 建議的檢查順序

當你懷疑規劃結果怪怪的時，建議依序檢查：

1. `/api/health`
2. `/api/debug/providers`
3. 最新 `test_runs/*.jsonl`
4. `searchMeta.errors`
5. 前端是否連到正確 port

## 12. 文件對照

- 總覽文件：[README.md](/C:/Users/zoech/Downloads/baseline/README.md)
- 詳細補充：[PROJECT_DETAILED_INTRO.md](/C:/Users/zoech/Downloads/baseline/PROJECT_DETAILED_INTRO.md)
