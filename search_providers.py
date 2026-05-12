from __future__ import annotations  # 允許前向型別提示

"""Provider adapters for external search and routing APIs."""  # 封裝外部 API 呼叫細節

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from dotenv import load_dotenv  # 載入 .env 中的 API key

load_dotenv()  # 讓 provider 可以直接從環境變數抓設定


class ProviderFailure(Exception):
    def __init__(self, provider: str, code: str, message: str) -> None:
        super().__init__(message)
        self.provider = provider  # 出錯的 provider 名稱
        self.code = code  # 錯誤代碼
        self.message = message  # 錯誤訊息


def _json_request(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[dict] = None,
    headers: Optional[dict] = None,
    provider: str,
) -> dict:
    # Centralize HTTP and JSON handling so each provider only describes its endpoint.
    request_headers = {"Content-Type": "application/json"}  # 預設使用 JSON
    if headers:
        request_headers.update(headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None  # POST/PUT 時才帶 body
    request = Request(url, data=data, headers=request_headers, method=method)  # 組出 HTTP request
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))  # 統一解析為 dict
    except HTTPError as error:
        code = "rate_limited" if error.code == 429 else "provider_error"
        try:
            detail = error.read().decode("utf-8")
        except Exception:
            detail = str(error)
        raise ProviderFailure(provider, code, f"{provider} API 回傳錯誤：{detail}") from error
    except URLError as error:
        raise ProviderFailure(provider, "provider_error", f"{provider} 連線失敗：{error.reason}") from error


def _ensure_env(name: str, provider: str) -> str:
    # Fail fast on missing secrets to keep later errors predictable.
    value = os.getenv(name, "").strip()  # 從環境變數抓 provider 所需設定
    if not value:
        raise ProviderFailure(provider, "missing_config", f"缺少必要環境變數：{name}")
    return value


@dataclass
class SerpApiWebSearchProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("SERPAPI_API_KEY", "serpapi")  # 可手動傳入，否則從環境變數讀

    def search(self, query: str, *, max_results: int = 5) -> List[dict]:
        # Public web search is used as lightweight evidence, not as the primary place source.
        payload = _json_request(
            "https://serpapi.com/search.json?" + urlencode(
                {
                    "engine": "google",
                    "q": query,
                    "api_key": self.api_key,
                    "num": max_results,
                    "hl": "zh-tw",
                }
            ),
            provider="serpapi",
        )
        organic_results = payload.get("organic_results", [])  # 只取一般搜尋結果
        if not organic_results:
            raise ProviderFailure("serpapi", "no_results", f"查無公開搜尋結果：{query}")
        return [  # 轉成 planner 內部共用格式
            {
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "snippet": item.get("snippet", ""),
                "source": "serpapi",
            }
            for item in organic_results[:max_results]
        ]


@dataclass
class GooglePlacesProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("GOOGLE_MAPS_API_KEY", "google_places")  # 與 routes 共用 Google key

    def search_places(self, *, query: str, max_results: int = 5, language: str = "zh-TW") -> List[dict]:
        # Normalize Google Places fields into the simplified shape used across the planner.
        response = _json_request(
            "https://places.googleapis.com/v1/places:searchText",
            method="POST",
            payload={"textQuery": query, "maxResultCount": max_results, "languageCode": language},
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": ",".join(
                    [
                        "places.id",
                        "places.displayName",
                        "places.formattedAddress",
                        "places.rating",
                        "places.googleMapsUri",
                        "places.location",
                        "places.primaryTypeDisplayName",
                        "places.editorialSummary",
                        "places.regularOpeningHours.weekdayDescriptions",
                    ]
                ),
            },
            provider="google_places",
        )
        places = response.get("places", [])  # Places API 回傳的地點清單
        if not places:
            raise ProviderFailure("google_places", "no_results", f"Google Places 查無結果：{query}")
        normalized = []  # 整理成前後端共用欄位
        for item in places[:max_results]:
            location = item.get("location") or {}
            normalized.append(
                {
                    "placeId": item.get("id"),
                    "name": (item.get("displayName") or {}).get("text", ""),
                    "address": item.get("formattedAddress", ""),
                    "rating": item.get("rating"),
                    "source": "google_places",
                    "sourceUrl": item.get("googleMapsUri"),
                    "location": {
                        "latitude": location.get("latitude"),
                        "longitude": location.get("longitude"),
                    },
                    "category": ((item.get("primaryTypeDisplayName") or {}).get("text") or "景點"),
                    "reviewSummary": ((item.get("editorialSummary") or {}).get("text") or ""),
                    "openingHours": ((item.get("regularOpeningHours") or {}).get("weekdayDescriptions") or []),
                }
            )
        return normalized


def mode_label(travel_mode: str) -> str:
    return {"TRANSIT": "大眾運輸", "DRIVE": "開車", "WALK": "步行"}.get(travel_mode, travel_mode)


def build_route_summary(travel_mode: str, distance_meters: int, warnings: List[str]) -> str:
    kilometers = round(distance_meters / 1000, 1)
    summary = f"{mode_label(travel_mode)}約 {kilometers} 公里"
    if warnings:
        summary += f"，注意事項：{'；'.join(warnings[:2])}"
    return summary


@dataclass
class GoogleRoutesProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("GOOGLE_MAPS_API_KEY", "google_routes")  # 與 places 共用 Google key

    def compute_route(self, *, origin: dict, destination: dict, travel_mode: str) -> Dict[str, Any]:
        # Route lookup is intentionally narrow: one origin, one destination, one requested mode.
        if origin.get("latitude") is None or origin.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "出發點缺少座標。")
        if destination.get("latitude") is None or destination.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "目的地缺少座標。")
        response = _json_request(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            method="POST",
            payload={
                "origin": {"location": {"latLng": origin}},
                "destination": {"location": {"latLng": destination}},
                "travelMode": travel_mode,
                "computeAlternativeRoutes": False,
                "languageCode": "zh-TW",
                "units": "METRIC",
            },
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": ",".join(
                    ["routes.duration", "routes.distanceMeters", "routes.warnings", "routes.localizedValues"]
                ),
            },
            provider="google_routes",
        )
        routes = response.get("routes", [])  # 路線 API 回傳的候選路線
        if not routes:
            raise ProviderFailure("google_routes", "no_results", "Google Routes 查無可行路線。")
        route = routes[0]  # 目前只取第一條代表路線
        seconds = int(str(route.get("duration", "0s")).rstrip("s") or 0)
        distance = int(route.get("distanceMeters", 0) or 0)
        warnings = route.get("warnings") or []
        return {  # 回傳 itinerary builder 需要的標準欄位
            "source": "google_routes",
            "durationMinutes": max(round(seconds / 60), 1),
            "distanceMeters": distance,
            "warnings": warnings,
            "summary": build_route_summary(travel_mode, distance, warnings),
            "modeLabel": mode_label(travel_mode),
        }


@dataclass
class ProviderRegistry:
    web: SerpApiWebSearchProvider  # 一般網頁搜尋
    maps: GooglePlacesProvider  # 地點搜尋
    routes: GoogleRoutesProvider  # 路線計算

    @classmethod
    def from_env(cls) -> "ProviderRegistry":
        # Build one registry so planning code can depend on interfaces instead of env vars.
        return cls(
            web=SerpApiWebSearchProvider(),
            maps=GooglePlacesProvider(),
            routes=GoogleRoutesProvider(),
        )
