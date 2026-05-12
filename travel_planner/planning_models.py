from __future__ import annotations  # 允許前向型別提示

"""Shared models and utility helpers for the trip planner."""  # planner 共用資料模型與工具函式

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from search_providers import ProviderFailure, ProviderRegistry


Place = Dict[str, Any]  # 代表單一地點的通用資料結構


class PlanningFailure(Exception):
    """Application-level failure that is safe to surface through the API."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        search_meta: Optional[dict] = None,
        status_code: int = 503,
    ) -> None:
        super().__init__(message)
        self.code = code  # 前端可辨識的錯誤代碼
        self.message = message  # 前端可顯示的錯誤訊息
        self.search_meta = search_meta or {}  # 出錯前已累積的搜尋 metadata
        self.status_code = status_code  # API 要回傳的 HTTP 狀態碼


@dataclass(frozen=True)
class PlanningProfile:
    origin: str
    destination: str
    trip_days: int
    travel_dates: str
    budget: int
    travel_style: str
    transport_needs: str
    route_needs: str
    stay_needs: str
    must_visit: List[str]
    must_eat: List[str]
    companions: str
    language: str
    currency: str
    pace_preference: str


@dataclass(frozen=True)
class PlaceFingerprint:
    normalized_name: str
    rounded_latitude: Optional[float]
    rounded_longitude: Optional[float]


@dataclass(frozen=True)
class RouteEvaluation:
    requested_mode: str
    resolved_mode: str
    mode_label: str
    duration_minutes: int
    distance_meters: int
    summary: str
    source: str
    warnings: List[str]

    def to_payload(self) -> dict:
        return {
            "requestedMode": self.requested_mode,
            "resolvedMode": self.resolved_mode,
            "modeLabel": self.mode_label,
            "durationMinutes": self.duration_minutes,
            "distanceMeters": self.distance_meters,
            "summary": self.summary,
            "source": self.source,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    severity: str
    message: str
    day_index: Optional[int] = None
    item_index: Optional[int] = None
    place_id: Optional[str] = None

    def to_payload(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "dayIndex": self.day_index,
            "itemIndex": self.item_index,
            "placeId": self.place_id,
        }


@dataclass
class DayPlanCandidate:
    date_label: str
    focus: str
    day_budget: int
    items: List[dict]
    issues: List[ValidationIssue] = field(default_factory=list)

    def to_payload(self) -> dict:
        return {
            "dateLabel": self.date_label,
            "focus": self.focus,
            "dayBudget": self.day_budget,
            "items": deepcopy(self.items),
            "validationIssues": [issue.to_payload() for issue in self.issues],
        }


@dataclass
class SearchSession:
    label: str  # 這次規劃是 single 還是 multi
    registry: ProviderRegistry  # 這次規劃可使用的 provider 集合

    def __post_init__(self) -> None:
        # SearchSession accumulates observability metadata alongside the planning run.
        self.queried_at = datetime.now(timezone.utc).isoformat()  # 記錄搜尋開始時間
        self.sources_used: List[str] = []  # 成功用到的資料來源
        self.provider_status: Dict[str, dict] = {}  # 各 provider 的最新狀態
        self.errors: List[dict] = []  # 所有累積錯誤
        self.route_cache: Dict[Tuple[float, float, float, float, str], dict] = {}  # 路線結果快取

    def record_success(self, provider: str, details: Optional[dict] = None) -> None:
        self.provider_status[provider] = {"status": "ok", "details": details or {}}  # 記錄 provider 成功
        if provider not in self.sources_used:
            self.sources_used.append(provider)

    def record_error(self, failure: ProviderFailure) -> None:
        self.provider_status[failure.provider] = {
            "status": failure.code,
            "details": {"message": failure.message},
        }
        self.errors.append(
            {
                "provider": failure.provider,
                "code": failure.code,
                "message": failure.message,
            }
        )

    def record_validation(self, issues: List[ValidationIssue]) -> None:
        if not issues:
            return
        self.provider_status["validator"] = {
            "status": "warning",
            "details": {"issueCount": len(issues), "issues": [issue.to_payload() for issue in issues[:10]]},
        }
        if "validator" not in self.sources_used:
            self.sources_used.append("validator")

    def fail(self, failure: ProviderFailure) -> None:
        self.record_error(failure)  # 先把 provider 錯誤寫進 metadata
        raise PlanningFailure(
            failure.code,
            failure.message,
            search_meta=self.to_meta(),
            status_code=503 if failure.code != "no_results" else 422,
        )

    def to_meta(self) -> dict:
        return {
            "label": self.label,
            "queriedAt": self.queried_at,
            "sourcesUsed": list(self.sources_used),
            "providerStatus": deepcopy(self.provider_status),
            "errors": deepcopy(self.errors),
        }


def split_values(raw_value: str) -> List[str]:
    # Accept multiple separators because the frontend sends free-form text fields.
    if not raw_value:
        return []
    normalized = raw_value
    for separator in [",", ";", "\n", "/", "、"]:
        normalized = normalized.replace(separator, "|")
    return [part.strip() for part in normalized.split("|") if part.strip()]


def summarize_companions(request_data: Dict[str, Any]) -> str:
    if request_data.get("companions"):  # 若前端直接給 companions 字串就優先採用
        return str(request_data["companions"])
    adults = int(request_data.get("adultCount", 0) or 0)
    children = int(request_data.get("childCount", 0) or 0)
    note = str(request_data.get("companionNote", "") or "").strip()
    parts: List[str] = []  # 否則用成人/小孩/備註組出描述
    if adults:
        parts.append(f"{adults} 位成人")
    if children:
        parts.append(f"{children} 位孩童")
    if note:
        parts.append(note)
    return "、".join(parts) if parts else "未提供旅伴資訊"


def build_request_profile(request_data: Dict[str, Any]) -> PlanningProfile:
    # Convert raw API input into an immutable profile shared by both planner variants.
    return PlanningProfile(
        origin=str(request_data["origin"]).strip(),
        destination=str(request_data["destination"]).strip(),
        trip_days=int(request_data["tripDays"]),
        travel_dates=str(request_data.get("travelDates", "") or "").strip(),
        budget=int(request_data.get("budget", 0) or 0),
        travel_style=str(request_data.get("travelStyle", "") or "").strip(),
        transport_needs=str(request_data.get("transportNeeds", "") or "").strip(),
        route_needs=str(request_data.get("routeNeeds", "") or "").strip(),
        stay_needs=str(request_data.get("stayNeeds", "") or "").strip(),
        must_visit=split_values(str(request_data.get("mustVisit", "") or "")),
        must_eat=split_values(str(request_data.get("mustEat", "") or "")),
        companions=summarize_companions(request_data),
        language=str(request_data.get("language", "zh-TW") or "zh-TW"),
        currency=str(request_data.get("currency", "TWD") or "TWD"),
        pace_preference=str(request_data.get("pacePreference", "balanced") or "balanced"),
    )


def maps_search_url(query: str) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"  # 組出可直接打開的 Google Maps 搜尋連結


def build_day_label(index: int, travel_dates: str) -> str:
    if not travel_dates:
        return f"Day {index + 1}"
    start_token = travel_dates.split("~")[0].strip()  # 只用起始日期推估 Day N 的日期
    try:
        start_date = datetime.fromisoformat(start_token)
        return f"Day {index + 1} | {(start_date + timedelta(days=index)).strftime('%Y-%m-%d')}"
    except ValueError:
        return f"Day {index + 1} | {travel_dates}"


def approximate_distance_meters(left: Place, right: Place) -> float:
    # Use haversine distance as a cheap proxy before asking the routes API for exact travel time.
    lat1 = left.get("latitude")
    lon1 = left.get("longitude")
    lat2 = right.get("latitude")
    lon2 = right.get("longitude")
    if None in (lat1, lon1, lat2, lon2):
        return float("inf")
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 6371000 * 2 * asin(sqrt(a))


def build_place_fingerprint(place: Place) -> PlaceFingerprint:
    # Fingerprints let us merge near-identical places returned by slightly different queries.
    location = place.get("location", {})
    normalized_name = "".join(ch.lower() for ch in str(place.get("name", "")) if ch.isalnum())
    latitude = location.get("latitude")
    longitude = location.get("longitude")
    return PlaceFingerprint(
        normalized_name=normalized_name,
        rounded_latitude=round(latitude, 3) if latitude is not None else None,
        rounded_longitude=round(longitude, 3) if longitude is not None else None,
    )
