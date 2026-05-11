from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from dotenv import load_dotenv

load_dotenv()


class ProviderFailure(Exception):
    def __init__(self, provider: str, code: str, message: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.code = code
        self.message = message


def _json_request(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[dict] = None,
    headers: Optional[dict] = None,
    provider: str,
) -> dict:
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        code = "rate_limited" if error.code == 429 else "provider_error"
        try:
            detail = error.read().decode("utf-8")
        except Exception:
            detail = str(error)
        raise ProviderFailure(provider, code, f"{provider} 回傳錯誤：{detail}") from error
    except URLError as error:
        raise ProviderFailure(provider, "provider_error", f"{provider} 連線失敗：{error.reason}") from error


def _ensure_env(name: str, provider: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ProviderFailure(provider, "missing_config", f"缺少必要環境變數：{name}")
    return value


@dataclass
class SerpApiWebSearchProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("SERPAPI_API_KEY", "serpapi")

    def search(self, query: str, *, max_results: int = 5) -> List[dict]:
        params = {
            "engine": "google",
            "q": query,
            "api_key": self.api_key,
            "num": max_results,
            "hl": "zh-tw",
        }
        url = "https://serpapi.com/search.json?" + urlencode(params)
        payload = _json_request(url, provider="serpapi")
        organic_results = payload.get("organic_results", [])
        if not organic_results:
            raise ProviderFailure("serpapi", "no_results", f"公開搜尋查不到「{query}」的結果")
        return [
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
        self.api_key = self.api_key or _ensure_env("GOOGLE_MAPS_API_KEY", "google_places")

    def search_places(self, *, query: str, max_results: int = 5, language: str = "zh-TW") -> List[dict]:
        # The query already includes destination city context from the planner layer.
        url = "https://places.googleapis.com/v1/places:searchText"
        payload = {
            "textQuery": query,
            "maxResultCount": max_results,
            "languageCode": language,
        }
        headers = {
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
        }
        response = _json_request(
            url,
            method="POST",
            payload=payload,
            headers=headers,
            provider="google_places",
        )
        places = response.get("places", [])
        if not places:
            raise ProviderFailure("google_places", "no_results", f"Google Places 查不到「{query}」的結果")
        normalized = []
        for item in places[:max_results]:
            display_name = (item.get("displayName") or {}).get("text", "")
            address = item.get("formattedAddress", "")
            rating = item.get("rating")
            summary = (item.get("editorialSummary") or {}).get("text", "")
            location = item.get("location") or {}
            normalized.append(
                {
                    "placeId": item.get("id"),
                    "name": display_name,
                    "address": address,
                    "rating": rating,
                    "source": "google_places",
                    "sourceUrl": item.get("googleMapsUri"),
                    "location": {
                        "latitude": location.get("latitude"),
                        "longitude": location.get("longitude"),
                    },
                    "category": ((item.get("primaryTypeDisplayName") or {}).get("text") or "地點"),
                    "reviewSummary": summary,
                    "openingHours": ((item.get("regularOpeningHours") or {}).get("weekdayDescriptions") or []),
                }
            )
        return normalized


@dataclass
class GoogleRoutesProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("GOOGLE_MAPS_API_KEY", "google_routes")

    def compute_route(self, *, origin: dict, destination: dict, travel_mode: str) -> Dict[str, Any]:
        # Routes always operate on concrete places selected inside the destination city plan.
        if origin.get("latitude") is None or origin.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "缺少起點座標，無法計算路線")
        if destination.get("latitude") is None or destination.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "缺少終點座標，無法計算路線")
        url = "https://routes.googleapis.com/directions/v2:computeRoutes"
        payload = {
            "origin": {
                "location": {
                    "latLng": {
                        "latitude": origin["latitude"],
                        "longitude": origin["longitude"],
                    }
                }
            },
            "destination": {
                "location": {
                    "latLng": {
                        "latitude": destination["latitude"],
                        "longitude": destination["longitude"],
                    }
                }
            },
            "travelMode": travel_mode,
            "computeAlternativeRoutes": False,
            "languageCode": "zh-TW",
            "units": "METRIC",
        }
        headers = {
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": ",".join(
                [
                    "routes.duration",
                    "routes.distanceMeters",
                    "routes.warnings",
                    "routes.localizedValues",
                ]
            ),
        }
        response = _json_request(
            url,
            method="POST",
            payload=payload,
            headers=headers,
            provider="google_routes",
        )
        routes = response.get("routes", [])
        if not routes:
            raise ProviderFailure("google_routes", "no_results", "Google Routes 無法計算這段路線")
        route = routes[0]
        seconds = int(str(route.get("duration", "0s")).rstrip("s") or 0)
        distance = int(route.get("distanceMeters", 0) or 0)
        warnings = route.get("warnings") or []
        return {
            "source": "google_routes",
            "durationMinutes": max(round(seconds / 60), 1),
            "distanceMeters": distance,
            "warnings": warnings,
            "summary": build_route_summary(travel_mode, distance, warnings),
            "modeLabel": mode_label(travel_mode),
        }


def build_route_summary(travel_mode: str, distance_meters: int, warnings: List[str]) -> str:
    km = round(distance_meters / 1000, 1)
    summary = f"{mode_label(travel_mode)}約 {km} 公里"
    if warnings:
        summary += f"，注意：{'；'.join(warnings[:2])}"
    return summary


def mode_label(travel_mode: str) -> str:
    return {
        "TRANSIT": "大眾運輸",
        "DRIVE": "計程車 / 自駕",
        "WALK": "步行",
    }.get(travel_mode, travel_mode)


@dataclass
class ProviderRegistry:
    web: SerpApiWebSearchProvider
    maps: GooglePlacesProvider
    routes: GoogleRoutesProvider

    @classmethod
    def from_env(cls) -> "ProviderRegistry":
        return cls(
            web=SerpApiWebSearchProvider(),
            maps=GooglePlacesProvider(),
            routes=GoogleRoutesProvider(),
        )
