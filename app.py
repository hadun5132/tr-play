from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from baseline import generate_single_plan
from multi_agent_crew import generate_multi_plan
from planner_core import PlanningFailure, build_comparison_summary


class TravelRequest(BaseModel):
    # City-level inputs drive every downstream provider query, so keep them explicit.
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


class PlanResponse(BaseModel):
    singlePlan: Dict[str, Any]
    multiPlan: Dict[str, Any]
    comparisonSummary: Dict[str, Any]
    searchMeta: Dict[str, Any]


app = FastAPI(title="Real Travel Planner API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

INDEX_FILE = Path(__file__).with_name("index.html")


@app.get("/")
def read_index() -> FileResponse:
    return FileResponse(INDEX_FILE)


@app.get("/api/health")
def health_check() -> dict:
    return {"status": "ok", "mode": "real-search"}


@app.post("/api/plan", response_model=PlanResponse)
def generate_plan(payload: TravelRequest):
    # We generate both plans from the same city pair so the comparison stays fair.
    request_data = payload.dict()
    try:
        single_plan, single_meta = generate_single_plan(request_data)
        multi_plan, multi_meta = generate_multi_plan(request_data)
    except PlanningFailure as failure:
        return JSONResponse(
            status_code=failure.status_code,
            content={
                "error": {
                    "code": failure.code,
                    "message": failure.message,
                },
                "searchMeta": failure.search_meta,
            },
        )

    comparison_summary = build_comparison_summary(single_plan, multi_plan)
    search_meta = merge_search_meta(single_meta, multi_meta)
    return {
        "singlePlan": single_plan,
        "multiPlan": multi_plan,
        "comparisonSummary": comparison_summary,
        "searchMeta": search_meta,
    }


def merge_search_meta(single_meta: Dict[str, Any], multi_meta: Dict[str, Any]) -> Dict[str, Any]:
    provider_status = {}
    provider_status.update(single_meta.get("providerStatus", {}))
    provider_status.update(multi_meta.get("providerStatus", {}))
    sources_used = []
    for source in list(single_meta.get("sourcesUsed", [])) + list(multi_meta.get("sourcesUsed", [])):
        if source not in sources_used:
            sources_used.append(source)
    return {
        "queriedAt": multi_meta.get("queriedAt") or single_meta.get("queriedAt"),
        "sourcesUsed": sources_used,
        "providerStatus": provider_status,
        "errors": list(single_meta.get("errors", [])) + list(multi_meta.get("errors", [])),
        "plans": {
            "single": single_meta,
            "multi": multi_meta,
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
