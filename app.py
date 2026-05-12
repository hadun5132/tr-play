from pathlib import Path  # 處理靜態檔案路徑
from typing import Any, Dict  # 補上回傳型別提示

from fastapi import FastAPI  # API 伺服器主體
from fastapi.middleware.cors import CORSMiddleware  # 允許前端跨網域呼叫
from fastapi.responses import FileResponse, JSONResponse  # 回首頁檔案與錯誤 JSON
from pydantic import BaseModel, Field  # 請求/回應資料模型

from multi_planner import generate_multi_plan  # 多 agent 版本入口
from single_planner import generate_single_plan  # 單 agent 版本入口
from travel_planner import PlanningFailure, build_comparison_summary  # 共用錯誤與比較摘要


class TravelRequest(BaseModel):
    """Public request schema kept stable for the existing frontend."""

    origin: str = Field(..., min_length=1)
    destination: str = Field(..., min_length=1)
    tripDays: int = Field(..., ge=1, le=14)
    travelDates: str = ""
    companions: str = ""
    adultCount: int = Field(0, ge=0)
    childCount: int = Field(0, ge=0)
    companionNote: str = ""
    transportNeeds: str = ""
    routeNeeds: str = ""
    stayNeeds: str = ""
    mustVisit: str = ""
    mustEat: str = ""
    budget: int = Field(..., ge=0)
    travelStyle: str = ""
    language: str = "zh-TW"
    currency: str = "TWD"
    pacePreference: str = "balanced"


class PlanResponse(BaseModel):  # API 會同時回傳單 agent 與多 agent 的結果
    """Public response schema that exposes both planner variants."""

    singlePlan: Dict[str, Any]
    multiPlan: Dict[str, Any]
    comparisonSummary: Dict[str, Any]
    searchMeta: Dict[str, Any]


app = FastAPI(title="Real Travel Planner API", version="3.0.0")  # 建立 FastAPI 應用
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])  # 讓前端可直接存取

INDEX_FILE = Path(__file__).with_name("index.html")  # 首頁 HTML 與 app.py 放在同層


@app.get("/")
def read_index() -> FileResponse:
    return FileResponse(INDEX_FILE)  # 直接回傳前端頁面


@app.get("/api/health")
def health_check() -> dict:
    return {"status": "ok", "mode": "real-search"}  # 提供前端/監控確認服務存活


@app.post("/api/plan", response_model=PlanResponse)
def generate_plan(payload: TravelRequest):
    request_data = payload.model_dump() if hasattr(payload, "model_dump") else payload.dict()  # 轉成純 dict，避免 planner 綁死 FastAPI/Pydantic
    try:
        single_plan, single_meta = generate_single_plan(request_data)  # 先跑單 agent 規劃
        multi_plan, multi_meta = generate_multi_plan(request_data)  # 再跑多 agent 規劃
    except PlanningFailure as failure:
        return JSONResponse(
            status_code=failure.status_code,
            content={
                "error": {"code": failure.code, "message": failure.message},
                "searchMeta": failure.search_meta,
            },
        )

    return {  # 一次把兩種規劃與比較資訊都回給前端
        "singlePlan": single_plan,
        "multiPlan": multi_plan,
        "comparisonSummary": build_comparison_summary(single_plan, multi_plan),
        "searchMeta": merge_search_meta(single_meta, multi_meta),
    }


def merge_search_meta(single_meta: Dict[str, Any], multi_meta: Dict[str, Any]) -> Dict[str, Any]:
    provider_status = dict(single_meta.get("providerStatus", {}))  # 先複製單 agent 的 provider 狀態
    provider_status.update(multi_meta.get("providerStatus", {}))  # 再補上多 agent 的 provider 狀態

    sources_used = []  # 去重後的資料來源清單
    for source in list(single_meta.get("sourcesUsed", [])) + list(multi_meta.get("sourcesUsed", [])):
        if source not in sources_used:
            sources_used.append(source)

    return {  # 前端只看一份 searchMeta，所以在這裡合併
        "queriedAt": multi_meta.get("queriedAt") or single_meta.get("queriedAt"),  # 優先使用較後執行的時間
        "sourcesUsed": sources_used,  # 合併去重後的來源
        "providerStatus": provider_status,  # 各 provider 的成功/失敗狀態
        "errors": list(single_meta.get("errors", [])) + list(multi_meta.get("errors", [])),  # 保留全部錯誤
        "plans": {"single": single_meta, "multi": multi_meta},  # 保留各自原始 metadata 方便前端細看
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)  # 本機直接啟動開發伺服器
