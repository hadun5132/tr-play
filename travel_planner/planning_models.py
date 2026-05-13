from __future__ import annotations

"""Shared models and utility helpers for the trip planner."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
import json
from math import asin, cos, radians, sin, sqrt
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus
from uuid import uuid4

from search_providers import ProviderFailure, ProviderRegistry


Place = Dict[str, Any]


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
        self.code = code
        self.message = message
        self.search_meta = search_meta or {}
        self.status_code = status_code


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


@dataclass(frozen=True)
class BudgetPlan:
    total_budget: int
    intercity_transport_budget: int
    lodging_budget: int
    local_transport_budget: int
    food_budget: int
    attraction_budget: int
    reserve_buffer: int
    daily_flexible_budget: int
    remaining_budget: int
    estimated: bool = True

    def to_payload(self) -> dict:
        return {
            "totalBudget": self.total_budget,
            "intercityTransportBudget": self.intercity_transport_budget,
            "lodgingBudget": self.lodging_budget,
            "localTransportBudget": self.local_transport_budget,
            "foodBudget": self.food_budget,
            "attractionBudget": self.attraction_budget,
            "reserveBuffer": self.reserve_buffer,
            "dailyFlexibleBudget": self.daily_flexible_budget,
            "remainingBudget": self.remaining_budget,
            "estimated": self.estimated,
        }


@dataclass(frozen=True)
class StrategyGuidance:
    search_topics: List[str]
    exclude_terms: List[str]
    transport_strategy: str
    lodging_area_hint: str
    budget_focus: str
    search_keywords: Dict[str, List[str]]
    reasoning: str
    used_llm: bool = False
    fallback_triggered: bool = False
    prompt_version: str = "strategy-v1"

    def to_payload(self) -> dict:
        return {
            "searchTopics": list(self.search_topics),
            "excludeTerms": list(self.exclude_terms),
            "transportStrategy": self.transport_strategy,
            "lodgingAreaHint": self.lodging_area_hint,
            "budgetFocus": self.budget_focus,
            "searchKeywords": deepcopy(self.search_keywords),
            "reasoning": self.reasoning,
            "usedLlm": self.used_llm,
            "fallbackTriggered": self.fallback_triggered,
            "promptVersion": self.prompt_version,
        }


@dataclass(frozen=True)
class PlanningBrief:
    summary: str
    planning_style: str
    pacing: str
    nightly_return_by: str
    budgeting_mode: str
    candidate_hints: Dict[str, List[str]]
    reasoning: str

    def to_payload(self) -> dict:
        return {
            "summary": self.summary,
            "planningStyle": self.planning_style,
            "pacing": self.pacing,
            "nightlyReturnBy": self.nightly_return_by,
            "budgetingMode": self.budgeting_mode,
            "candidateHints": deepcopy(self.candidate_hints),
            "reasoning": self.reasoning,
        }


@dataclass(frozen=True)
class FlightSegment:
    mode: str
    departure_anchor: str
    arrival_anchor: str
    estimated_fare_range: str
    booking_required: bool
    notes: str

    def to_payload(self) -> dict:
        return {
            "mode": self.mode,
            "departureAnchor": self.departure_anchor,
            "arrivalAnchor": self.arrival_anchor,
            "estimatedFareRange": self.estimated_fare_range,
            "bookingRequired": self.booking_required,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class DiscussionRound:
    role: str
    stance: str
    summary: str
    decisions: List[str]

    def to_payload(self) -> dict:
        return {
            "role": self.role,
            "stance": self.stance,
            "summary": self.summary,
            "decisions": list(self.decisions),
        }


@dataclass
class DayPlanCandidate:
    date_label: str
    focus: str
    day_budget: int
    items: List[dict]
    available_start_time: str
    available_end_time: str
    planned_end_time: str
    total_travel_minutes: int
    total_stay_minutes: int
    planned_spend: int
    category_spend: Dict[str, int]
    remaining_budget_after_day: int
    issues: List[ValidationIssue] = field(default_factory=list)

    def to_payload(self) -> dict:
        return {
            "dateLabel": self.date_label,
            "focus": self.focus,
            "dayBudget": self.day_budget,
            "availableStartTime": self.available_start_time,
            "availableEndTime": self.available_end_time,
            "plannedEndTime": self.planned_end_time,
            "totalTravelMinutes": self.total_travel_minutes,
            "totalStayMinutes": self.total_stay_minutes,
            "plannedSpend": self.planned_spend,
            "categorySpend": deepcopy(self.category_spend),
            "remainingBudgetAfterDay": self.remaining_budget_after_day,
            "items": deepcopy(self.items),
            "validationIssues": [issue.to_payload() for issue in self.issues],
        }


@dataclass
class SearchSession:
    label: str
    registry: ProviderRegistry

    def __post_init__(self) -> None:
        self.queried_at = datetime.now(timezone.utc).isoformat()
        self.trace_schema_version = "3"
        self.run_id = uuid4().hex[:8]
        self.sources_used: List[str] = []
        self.provider_status: Dict[str, dict] = {}
        self.provider_trace_stats: Dict[str, dict] = {}
        self.errors: List[dict] = []
        self.route_cache: Dict[Tuple[float, float, float, float, str], dict] = {}
        self.notes: Dict[str, Any] = {}
        self.strategy: Optional[StrategyGuidance] = None
        self.brief: Optional[PlanningBrief] = None
        self.planning_log_summary: List[str] = []
        self.discussion_rounds: List[dict] = []
        self.repair_applied = False
        self.finished = False
        self.trace_file = self._build_trace_file()
        self._write_trace(
            "session_started",
            {
                "label": self.label,
                "queriedAt": self.queried_at,
            },
        )

    def _build_trace_file(self) -> str:
        configured_dir = os.environ.get("TRAVEL_PLANNER_TRACE_DIR", "").strip()
        base_dir = Path(configured_dir) if configured_dir else Path(__file__).resolve().parent.parent / "test_runs"
        base_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        return str((base_dir / f"{timestamp}_{self.label}_{self.run_id}.jsonl").resolve())

    def _write_trace(self, step: str, details: Optional[dict] = None) -> None:
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "traceSchemaVersion": self.trace_schema_version,
            "runId": self.run_id,
            "label": self.label,
            "step": step,
            "details": deepcopy(details or {}),
        }
        with Path(self.trace_file).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def step(self, step: str, **details: Any) -> None:
        label = details.get("summary") or details.get("message") or step.replace("_", " ")
        if isinstance(label, str):
            trimmed = label.strip()
            if trimmed and len(self.planning_log_summary) < 12:
                self.planning_log_summary.append(trimmed)
        self._write_trace(step, details)

    def finish(self, status: str, **details: Any) -> None:
        if self.finished:
            return
        self.finished = True
        self._flush_provider_trace_summary()
        self._write_trace(
            "session_finished",
            {
                "status": status,
                **details,
            },
        )

    def record_success(self, provider: str, details: Optional[dict] = None) -> None:
        self.provider_status[provider] = {"status": "ok", "details": details or {}}
        if provider not in self.sources_used:
            self.sources_used.append(provider)
        self._record_provider_trace(provider, "provider_success", details or {})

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
        self._record_provider_trace(
            failure.provider,
            "provider_error",
            {
                "provider": failure.provider,
                "code": failure.code,
                "message": failure.message,
            },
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
        self._write_trace(
            "validation_recorded",
            {
                "issueCount": len(issues),
                "issues": [issue.to_payload() for issue in issues[:10]],
            },
        )

    def record_strategy(self, strategy: StrategyGuidance) -> None:
        self.strategy = strategy
        self.provider_status["strategy_agent"] = {
            "status": "ok" if strategy.used_llm or not strategy.fallback_triggered else "fallback",
            "details": strategy.to_payload(),
        }
        if strategy.used_llm:
            if "openai_strategy" not in self.sources_used:
                self.sources_used.append("openai_strategy")
        elif "strategy_agent" not in self.sources_used:
            self.sources_used.append("strategy_agent")
        self._write_trace(
            "strategy_recorded",
            {
                "usedLlm": strategy.used_llm,
                "fallbackTriggered": strategy.fallback_triggered,
                "promptVersion": strategy.prompt_version,
            },
        )

    def record_brief(self, brief: PlanningBrief) -> None:
        self.brief = brief
        self.provider_status["planning_brief"] = {
            "status": "ok",
            "details": brief.to_payload(),
        }
        if "planning_brief" not in self.sources_used:
            self.sources_used.append("planning_brief")
        self.step("planning_brief_recorded", summary=brief.summary, nightlyReturnBy=brief.nightly_return_by)

    def record_discussion_round(self, round_item: DiscussionRound) -> None:
        payload = round_item.to_payload()
        self.discussion_rounds.append(payload)
        self.step("discussion_round_recorded", summary=round_item.summary, role=round_item.role, stance=round_item.stance)

    def record_repair(self, summary: str) -> None:
        self.repair_applied = True
        self.step("repair_recorded", summary=summary)

    def set_api_status_summary(self) -> None:
        llm_state = "connected" if (self.strategy and self.strategy.used_llm) or self.brief else "fallback"
        maps_state = self.provider_status.get("google_places", {}).get("status", "idle")
        routes_state = self.provider_status.get("google_routes", {}).get("status", "idle")
        web_state = self.provider_status.get("serpapi", {}).get("status", "idle")
        self.notes["apiStatusSummary"] = {
            "llm": llm_state,
            "places": maps_state,
            "routes": routes_state,
            "web": web_state,
        }

    def note(self, key: str, value: Any) -> None:
        self.notes[key] = deepcopy(value)
        self._write_trace("note_recorded", {"key": key, "value": value})

    def fail(self, failure: ProviderFailure) -> None:
        self.record_error(failure)
        self.finish("failed", provider=failure.provider, code=failure.code)
        raise PlanningFailure(
            failure.code,
            failure.message,
            search_meta=self.to_meta(),
            status_code=503 if failure.code != "no_results" else 422,
        )

    def to_meta(self) -> dict:
        self.set_api_status_summary()
        return {
            "label": self.label,
            "queriedAt": self.queried_at,
            "sourcesUsed": list(self.sources_used),
            "providerStatus": deepcopy(self.provider_status),
            "errors": deepcopy(self.errors),
            "llmUsed": bool(self.strategy and self.strategy.used_llm),
            "strategyPromptVersion": self.strategy.prompt_version if self.strategy else "",
            "fallbackTriggered": bool(self.strategy and self.strategy.fallback_triggered),
            "planningLogSummary": list(self.planning_log_summary),
            "decisionTraceId": self.run_id,
            "discussionRounds": deepcopy(self.discussion_rounds),
            "repairApplied": self.repair_applied,
            "evidenceStats": {
                provider: {
                    "success": stats["success"],
                    "error": stats["error"],
                }
                for provider, stats in self.provider_trace_stats.items()
            },
            "apiStatusSummary": deepcopy(self.notes.get("apiStatusSummary", {})),
            "notes": deepcopy(self.notes),
            "traceFile": self.trace_file,
            "runId": self.run_id,
        }

    def _record_provider_trace(self, provider: str, step: str, payload: dict) -> None:
        stats = self.provider_trace_stats.setdefault(provider, {"provider": provider, "success": 0, "error": 0, "samples": []})
        if step == "provider_success":
            stats["success"] += 1
        else:
            stats["error"] += 1
        if provider == "google_routes":
            if len(stats["samples"]) < 4:
                stats["samples"].append({"step": step, "details": deepcopy(payload)})
            return
        self._write_trace(step, {"provider": provider, **deepcopy(payload)} if "provider" not in payload else payload)

    def _flush_provider_trace_summary(self) -> None:
        if not self.provider_trace_stats:
            return
        summary = {}
        for provider, stats in self.provider_trace_stats.items():
            summary[provider] = {
                "success": stats["success"],
                "error": stats["error"],
                "samples": deepcopy(stats["samples"]),
            }
        self._write_trace("provider_summary", summary)


def split_values(raw_value: str) -> List[str]:
    if not raw_value:
        return []
    normalized = raw_value
    for separator in [",", "，", ";", "；", "\n", "/", "／", "|", "｜", "、"]:
        normalized = normalized.replace(separator, "|")
    return [part.strip() for part in normalized.split("|") if part.strip()]


def summarize_companions(request_data: Dict[str, Any]) -> str:
    if request_data.get("companions"):
        return str(request_data["companions"])
    adults = int(request_data.get("adultCount", 0) or 0)
    children = int(request_data.get("childCount", 0) or 0)
    note = str(request_data.get("companionNote", "") or "").strip()
    parts: List[str] = []
    if adults:
        parts.append(f"{adults} adults")
    if children:
        parts.append(f"{children} children")
    if note:
        parts.append(note)
    return ", ".join(parts) if parts else "unspecified group"


def build_request_profile(request_data: Dict[str, Any]) -> PlanningProfile:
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
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"


def build_day_label(index: int, travel_dates: str) -> str:
    if not travel_dates:
        return f"Day {index + 1}"
    normalized = travel_dates.replace("～", "~")
    start_token = normalized.split("~")[0].strip()
    try:
        start_date = datetime.fromisoformat(start_token)
        return f"Day {index + 1} | {(start_date + timedelta(days=index)).strftime('%Y-%m-%d')}"
    except ValueError:
        return f"Day {index + 1} | {travel_dates}"


def approximate_distance_meters(left: dict, right: dict) -> float:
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
    location = place.get("location", {})
    normalized_name = "".join(ch.lower() for ch in str(place.get("name", "")) if ch.isalnum())
    latitude = location.get("latitude")
    longitude = location.get("longitude")
    return PlaceFingerprint(
        normalized_name=normalized_name,
        rounded_latitude=round(latitude, 3) if latitude is not None else None,
        rounded_longitude=round(longitude, 3) if longitude is not None else None,
    )


def parse_clock(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


def combine_date_and_clock(day_date: Optional[datetime], value: str) -> datetime:
    base_date = day_date or datetime(2026, 1, 1)
    parsed = parse_clock(value)
    return datetime.combine(base_date.date(), parsed)


def format_clock(value: datetime) -> str:
    return value.strftime("%H:%M")


def compute_place_cost(place: Place, segment_type: str) -> int:
    if segment_type == "lodging":
        return int(place.get("estimatedNightlyCost") or 0)
    if segment_type == "food":
        return int(place.get("estimatedCost") or 450)
    return int(place.get("estimatedCost") or 250)


def build_budget_plan(profile: PlanningProfile, intercity_transport: dict, lodging_choice: Place) -> BudgetPlan:
    total_budget = max(int(profile.budget or 0), 0)
    intercity_budget = int(intercity_transport.get("estimatedRoundTripCost") or 0)
    nightly_cost = int(lodging_choice.get("estimatedNightlyCost") or 0)
    lodging_budget = nightly_cost * max(profile.trip_days - 1, 1)

    remainder_after_fixed = max(total_budget - intercity_budget - lodging_budget, 0)
    reserve_buffer = min(max(int(total_budget * 0.1), 500), remainder_after_fixed)
    flexible_pool = max(remainder_after_fixed - reserve_buffer, 0)

    local_transport_budget = int(flexible_pool * 0.2)
    food_budget = int(flexible_pool * 0.45)
    attraction_budget = max(flexible_pool - local_transport_budget - food_budget, 0)
    daily_flexible_budget = flexible_pool // max(profile.trip_days, 1)
    remaining_budget = max(
        total_budget
        - intercity_budget
        - lodging_budget
        - reserve_buffer
        - local_transport_budget
        - food_budget
        - attraction_budget,
        0,
    )

    return BudgetPlan(
        total_budget=total_budget,
        intercity_transport_budget=intercity_budget,
        lodging_budget=lodging_budget,
        local_transport_budget=local_transport_budget,
        food_budget=food_budget,
        attraction_budget=attraction_budget,
        reserve_buffer=reserve_buffer,
        daily_flexible_budget=daily_flexible_budget,
        remaining_budget=remaining_budget,
        estimated=True,
    )
