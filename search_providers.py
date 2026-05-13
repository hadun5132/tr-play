from __future__ import annotations

"""Provider adapters for external search, routing, and optional LLM strategy APIs."""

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
        raise ProviderFailure(provider, code, f"{provider} API request failed: {detail}") from error
    except URLError as error:
        raise ProviderFailure(provider, "provider_error", f"{provider} is unreachable: {error.reason}") from error


def _optional_env(name: str) -> str:
    return os.getenv(name, "").strip()


def _ensure_env(name: str, provider: str) -> str:
    value = _optional_env(name)
    if not value:
        raise ProviderFailure(provider, "missing_config", f"Missing environment variable: {name}")
    return value


@dataclass
class SerpApiWebSearchProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("SERPAPI_API_KEY", "serpapi")

    def search(self, query: str, *, max_results: int = 5) -> List[dict]:
        payload = _json_request(
            "https://serpapi.com/search.json?"
            + urlencode(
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
        organic_results = payload.get("organic_results", [])
        if not organic_results:
            raise ProviderFailure("serpapi", "no_results", f"No web results for query: {query}")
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
        places = response.get("places", [])
        if not places:
            raise ProviderFailure("google_places", "no_results", f"No Places results for query: {query}")
        normalized = []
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
                    "category": ((item.get("primaryTypeDisplayName") or {}).get("text") or "place"),
                    "reviewSummary": ((item.get("editorialSummary") or {}).get("text") or ""),
                    "openingHours": ((item.get("regularOpeningHours") or {}).get("weekdayDescriptions") or []),
                }
            )
        return normalized


def mode_label(travel_mode: str) -> str:
    return {"TRANSIT": "Transit", "DRIVE": "Drive", "WALK": "Walk"}.get(travel_mode, travel_mode)


def build_route_summary(travel_mode: str, distance_meters: int, warnings: List[str]) -> str:
    kilometers = round(distance_meters / 1000, 1)
    summary = f"{mode_label(travel_mode)} for {kilometers} km"
    if warnings:
        summary += f"; warnings: {', '.join(warnings[:2])}"
    return summary


@dataclass
class GoogleRoutesProvider:
    api_key: Optional[str] = None

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _ensure_env("GOOGLE_MAPS_API_KEY", "google_routes")

    def compute_route(self, *, origin: dict, destination: dict, travel_mode: str) -> Dict[str, Any]:
        if origin.get("latitude") is None or origin.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "Route origin is missing coordinates")
        if destination.get("latitude") is None or destination.get("longitude") is None:
            raise ProviderFailure("google_routes", "provider_error", "Route destination is missing coordinates")
        payload = {
            "origin": {"location": {"latLng": origin}},
            "destination": {"location": {"latLng": destination}},
            "travelMode": travel_mode,
            "computeAlternativeRoutes": False,
            "languageCode": "zh-TW",
            "units": "METRIC",
        }
        if travel_mode == "TRANSIT":
            payload["transitPreferences"] = {
                "allowedTravelModes": ["TRAIN", "RAIL", "SUBWAY", "BUS"],
                "routingPreference": "FEWER_TRANSFERS",
            }
        response = _json_request(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            method="POST",
            payload=payload,
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": ",".join(
                    [
                        "routes.duration",
                        "routes.distanceMeters",
                        "routes.warnings",
                        "routes.localizedValues",
                        "routes.travelAdvisory.transitFare",
                        "routes.legs.steps.travelMode",
                        "routes.legs.steps.transitDetails",
                    ]
                ),
            },
            provider="google_routes",
        )
        routes = response.get("routes", [])
        if not routes:
            raise ProviderFailure("google_routes", "no_results", "No route results")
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


@dataclass
class OpenAIStrategyProvider:
    api_key: Optional[str] = None
    model: str = "gpt-4o-mini"

    def __post_init__(self) -> None:
        self.api_key = self.api_key or _optional_env("OPENAI_API_KEY")
        self.enabled = bool(self.api_key)

    def _invoke_json(self, *, system_prompt: str, payload: dict) -> dict:
        if not self.enabled:
            raise ProviderFailure("openai_strategy", "missing_config", "Missing OPENAI_API_KEY")
        try:
            from langchain_openai import ChatOpenAI
        except Exception as error:  # pragma: no cover
            raise ProviderFailure("openai_strategy", "provider_error", f"LLM import failed: {error}") from error

        llm = ChatOpenAI(model=self.model, api_key=self.api_key, temperature=0)
        try:
            message = llm.invoke(
                [
                    ("system", system_prompt),
                    ("human", json.dumps(payload, ensure_ascii=False)),
                ]
            )
        except Exception as error:  # pragma: no cover
            raise ProviderFailure("openai_strategy", "provider_error", f"LLM request failed: {error}") from error

        content = getattr(message, "content", "")
        if isinstance(content, list):
            content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
        try:
            return json.loads(content)
        except Exception as error:
            raise ProviderFailure("openai_strategy", "invalid_response", f"LLM returned invalid JSON: {error}") from error

    def plan_strategy(self, profile_payload: dict) -> dict:
        prompt = (
            "You are a travel planning strategy assistant. "
            "Return strict JSON with keys: searchTopics, excludeTerms, transportStrategy, "
            "lodgingAreaHint, budgetFocus, searchKeywords, reasoning. "
            "searchKeywords must contain arrays for lodging, attractions, food, transport. "
            "Keep outputs concise and practical."
        )
        return self._invoke_json(system_prompt=prompt, payload=profile_payload)

    def build_brief(self, profile_payload: dict) -> dict:
        prompt = (
            "You are a travel planner that prepares a concise planning brief before itinerary generation. "
            "Return strict JSON with keys: summary, planningStyle, pacing, nightlyReturnBy, budgetingMode, "
            "candidateHints, reasoning. candidateHints must contain arrays for lodging, attractions, food, transport. "
            "The brief should prefer realistic schedules and human-like routing."
        )
        return self._invoke_json(system_prompt=prompt, payload=profile_payload)

    def discuss_alternative(self, *, base_plan: dict, profile_payload: dict) -> dict:
        prompt = (
            "You are simulating a two-voice itinerary discussion. "
            "Return strict JSON with keys: rounds, alternativeStyle, budgetAdjustment, paceAdjustment, "
            "foodEmphasis, neighborhoodPreference, summary, rationale. "
            "rounds must be an array of objects with keys role, stance, summary, decisions."
        )
        return self._invoke_json(
            system_prompt=prompt,
            payload={"profile": profile_payload, "basePlan": base_plan},
        )


@dataclass
class ProviderRegistry:
    web: SerpApiWebSearchProvider
    maps: GooglePlacesProvider
    routes: GoogleRoutesProvider
    llm: Optional[OpenAIStrategyProvider] = None

    @classmethod
    def from_env(cls) -> "ProviderRegistry":
        return cls(
            web=SerpApiWebSearchProvider(),
            maps=GooglePlacesProvider(),
            routes=GoogleRoutesProvider(),
            llm=OpenAIStrategyProvider(),
        )
