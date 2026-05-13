import json
import os
from pathlib import Path
from typing import Any, Dict
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from multi_planner import generate_multi_plan
from search_providers import ProviderFailure, ProviderRegistry
from single_planner import generate_single_plan
from travel_planner import PlanningFailure, build_comparison_summary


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
    travelStyle: str = ""
    language: str = "zh-TW"
    currency: str = "TWD"
    pacePreference: str = "balanced"


class PlanResponse(BaseModel):
    """Public response schema that exposes both planner variants."""

    singlePlan: Dict[str, Any]
    multiPlan: Dict[str, Any]
    comparisonSummary: Dict[str, Any]
    searchMeta: Dict[str, Any]


app = FastAPI(title="Real Travel Planner API", version="5.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

INDEX_FILE = Path(__file__).with_name("index.html")


@app.get("/")
def read_index() -> FileResponse:
    return FileResponse(INDEX_FILE)


@app.get("/api/health")
def health_check() -> dict:
    return {"status": "ok", "mode": "ai-core-planner"}


@app.get("/api/debug/providers")
def debug_providers() -> dict:
    return {
        "providers": {
            "openai": probe_openai(),
            "serpapi": probe_serpapi(),
            "googleMaps": probe_google_maps(),
        }
    }


@app.post("/api/plan", response_model=PlanResponse)
def generate_plan(payload: TravelRequest):
    request_data = payload.model_dump() if hasattr(payload, "model_dump") else payload.dict()
    try:
        registry = ProviderRegistry.from_env()
        single_plan, single_meta = generate_single_plan(request_data, registry)
        multi_plan, multi_meta = generate_multi_plan(request_data, registry)
    except ProviderFailure as failure:
        return JSONResponse(
            status_code=503,
            content={
                "error": {"code": failure.code, "message": failure.message},
                "searchMeta": {},
            },
        )
    except PlanningFailure as failure:
        return JSONResponse(
            status_code=failure.status_code,
            content={
                "error": {"code": failure.code, "message": failure.message},
                "searchMeta": failure.search_meta,
            },
        )

    return {
        "singlePlan": single_plan,
        "multiPlan": multi_plan,
        "comparisonSummary": build_comparison_summary(single_plan, multi_plan),
        "searchMeta": merge_search_meta(single_meta, multi_meta),
    }


def merge_search_meta(single_meta: Dict[str, Any], multi_meta: Dict[str, Any]) -> Dict[str, Any]:
    provider_status = dict(single_meta.get("providerStatus", {}))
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
        "plans": {"single": single_meta, "multi": multi_meta},
        "traceFiles": {
            "single": single_meta.get("traceFile", ""),
            "multi": multi_meta.get("traceFile", ""),
        },
        "llmUsed": bool(single_meta.get("llmUsed") or multi_meta.get("llmUsed")),
        "strategyPromptVersion": multi_meta.get("strategyPromptVersion") or single_meta.get("strategyPromptVersion"),
        "fallbackTriggered": bool(single_meta.get("fallbackTriggered") or multi_meta.get("fallbackTriggered")),
        "repairApplied": bool(single_meta.get("repairApplied") or multi_meta.get("repairApplied")),
    }


def probe_openai() -> dict:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "status": "missing", "message": "OPENAI_API_KEY 未設定"}
    request = Request(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    return run_probe("openai", request, success_parser=lambda payload: f"models={len(payload.get('data', []))}")


def probe_serpapi() -> dict:
    api_key = os.getenv("SERPAPI_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "status": "missing", "message": "SERPAPI_API_KEY 未設定"}
    request = Request(
        f"https://serpapi.com/search.json?engine=google&q=Taipei&api_key={api_key}&num=1&hl=zh-tw"
    )
    return run_probe(
        "serpapi",
        request,
        success_parser=lambda payload: payload.get("error") or f"organic_results={len(payload.get('organic_results', []))}",
        error_from_payload=True,
    )


def probe_google_maps() -> dict:
    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "status": "missing", "message": "GOOGLE_MAPS_API_KEY 未設定"}
    body = json.dumps(
        {"textQuery": "Taipei Main Station", "maxResultCount": 1, "languageCode": "zh-TW"}
    ).encode("utf-8")
    request = Request(
        "https://places.googleapis.com/v1/places:searchText",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": "places.id,places.displayName,places.googleMapsUri",
        },
    )
    return run_probe("google_maps", request, success_parser=lambda payload: f"places={len(payload.get('places', []))}")


def run_probe(name: str, request: Request, *, success_parser, error_from_payload: bool = False) -> dict:
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
            detail = success_parser(payload)
            if error_from_payload and payload.get("error"):
                return {"ok": False, "status": response.status, "message": str(detail)}
            return {"ok": True, "status": response.status, "message": str(detail)}
    except HTTPError as error:
        try:
            detail = error.read().decode("utf-8")
        except Exception:
            detail = str(error)
        return {"ok": False, "status": error.code, "message": detail}
    except URLError as error:
        return {"ok": False, "status": "network_error", "message": str(error.reason)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
