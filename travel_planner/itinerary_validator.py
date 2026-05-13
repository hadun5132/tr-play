from __future__ import annotations

"""Validation rules that keep generated itineraries geographically coherent."""

from collections import Counter
from typing import Iterable, List, Optional

from .planning_models import ValidationIssue, combine_date_and_clock


MAX_TRANSIT_MINUTES = 75
MAX_WALK_MINUTES = 30
MAX_DRIVE_MINUTES = 60
MAX_DAY_END_TIME = "21:00"
MAX_BASE_DISTANCE_METERS = 18000
MAX_DAY_STOPS = 5
MEAL_DISTANCE_WARNING_METERS = 3500


def validate_itinerary_days(days: List[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    issues.extend(_find_duplicate_places(days))
    issues.extend(_find_long_segments(days))
    issues.extend(_find_transport_fallbacks(days))
    issues.extend(_find_backtracking(days))
    issues.extend(_find_day_too_long(days))
    issues.extend(_find_budget_problems(days))
    issues.extend(_find_remote_meals(days))
    issues.extend(_find_return_transport_gaps(days))
    issues.extend(_find_overpacked_days(days))
    issues.extend(_find_scattered_days(days))
    return issues


def _find_duplicate_places(days: Iterable[dict]) -> List[ValidationIssue]:
    place_rows = []
    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.get("items", [])):
            place_id = item.get("placeId")
            if not place_id:
                continue
            if item.get("segmentType") == "transport":
                continue
            if item.get("title", "").startswith("Return to "):
                continue
            if place_id:
                place_rows.append((place_id, day_index, item_index, item.get("title", "")))
    counts = Counter(row[0] for row in place_rows)
    issues: List[ValidationIssue] = []
    for place_id, day_index, item_index, title in place_rows:
        if counts[place_id] > 1:
            issues.append(
                ValidationIssue(
                    code="duplicate_place",
                    severity="error",
                    message=f"{title} is scheduled more than once.",
                    day_index=day_index,
                    item_index=item_index,
                    place_id=place_id,
                )
            )
    return issues


def _find_long_segments(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.get("items", [])):
            requested = item.get("requestedTransport", "")
            minutes = int(item.get("travelMinutes") or 0)
            limit = _mode_limit(requested)
            if minutes > limit:
                issues.append(
                    ValidationIssue(
                        code="long_segment",
                        severity="error",
                        message=f"{item.get('title', 'Stop')} requires {minutes} minutes of travel.",
                        day_index=day_index,
                        item_index=item_index,
                        place_id=item.get("placeId"),
                    )
                )
    return issues


def _find_transport_fallbacks(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.get("items", [])):
            requested = item.get("requestedTransport")
            resolved = item.get("resolvedTransport")
            if requested and resolved and requested != resolved:
                severity = "warning"
                if requested == "TRANSIT" and resolved == "WALK" and int(item.get("travelMinutes") or 0) > 20:
                    severity = "error"
                issues.append(
                    ValidationIssue(
                        code="transport_fallback",
                        severity=severity,
                        message=f"{item.get('title', 'Stop')} fell back from {requested} to {resolved}.",
                        day_index=day_index,
                        item_index=item_index,
                        place_id=item.get("placeId"),
                    )
                )
    return issues


def _find_backtracking(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        distances = [int(item.get("distanceFromBaseMeters") or 0) for item in day.get("items", [])]
        if len(distances) < 3:
            continue
        for first, second, third in zip(distances, distances[1:], distances[2:]):
            if first > second * 1.6 and third > second * 1.6:
                issues.append(
                    ValidationIssue(
                        code="backtracking_route",
                        severity="warning",
                        message="The route appears to zig-zag away from the lodging base.",
                        day_index=day_index,
                    )
                )
                break
    return issues


def _find_day_too_long(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    limit = combine_date_and_clock(None, MAX_DAY_END_TIME)
    for day_index, day in enumerate(days):
        planned_end = day.get("plannedEndTime")
        if not planned_end:
            continue
        if combine_date_and_clock(None, planned_end) > limit:
            issues.append(
                ValidationIssue(
                    code="day_too_long",
                    severity="error",
                    message=f"{day.get('dateLabel', f'Day {day_index + 1}')} ends too late.",
                    day_index=day_index,
                )
            )
    return issues


def _find_budget_problems(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        planned_spend = int(day.get("plannedSpend") or 0)
        day_budget = int(day.get("dayBudget") or 0)
        if day_budget and planned_spend > day_budget:
            issues.append(
                ValidationIssue(
                    code="budget_exceeded",
                    severity="error",
                    message=f"{day.get('dateLabel', f'Day {day_index + 1}')} exceeds the daily flexible budget.",
                    day_index=day_index,
                )
            )
        category_spend = day.get("categorySpend") or {}
        if int(category_spend.get("food", 0)) > max(day_budget // 2, 1):
            issues.append(
                ValidationIssue(
                    code="budget_bucket_underfunded",
                    severity="warning",
                    message="Food spending is dominating the daily budget allocation.",
                    day_index=day_index,
                )
            )
    return issues


def _find_remote_meals(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.get("items", [])):
            if item.get("segmentType") != "food":
                continue
            distance = int(item.get("travelFromPrevious", {}).get("distanceMeters") or 0)
            if distance > MEAL_DISTANCE_WARNING_METERS:
                issues.append(
                    ValidationIssue(
                        code="meal_too_far",
                        severity="warning",
                        message=f"{item.get('title', 'Meal stop')} is too far from the previous stop.",
                        day_index=day_index,
                        item_index=item_index,
                        place_id=item.get("placeId"),
                    )
                )
    return issues


def _find_return_transport_gaps(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    if not days:
        return issues
    last_day_index = len(days) - 1
    last_day = days[last_day_index]
    available_end = last_day.get("availableEndTime")
    planned_end = last_day.get("plannedEndTime")
    if available_end and planned_end and combine_date_and_clock(None, planned_end) > combine_date_and_clock(None, available_end):
        issues.append(
            ValidationIssue(
                code="return_transport_not_reserved",
                severity="error",
                message="The final day does not leave enough time for the return trip.",
                day_index=last_day_index,
            )
        )
    return issues


def _find_overpacked_days(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        visit_count = sum(1 for item in day.get("items", []) if item.get("segmentType") in {"food", "attraction"})
        if visit_count > MAX_DAY_STOPS:
            issues.append(
                ValidationIssue(
                    code="day_overpacked",
                    severity="warning",
                    message=f"{day.get('dateLabel', f'Day {day_index + 1}')} is carrying too many stops.",
                    day_index=day_index,
                )
            )
    return issues


def _find_scattered_days(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for day_index, day in enumerate(days):
        distances = [
            int(item.get("distanceFromBaseMeters") or 0)
            for item in day.get("items", [])
            if item.get("segmentType") in {"food", "attraction"}
        ]
        if distances and max(distances) > MAX_BASE_DISTANCE_METERS:
            issues.append(
                ValidationIssue(
                    code="day_too_scattered",
                    severity="warning",
                    message="The day spreads too far from the lodging base and may feel tiring.",
                    day_index=day_index,
                )
            )
    return issues


def _mode_limit(requested_mode: Optional[str]) -> int:
    if requested_mode == "WALK":
        return MAX_WALK_MINUTES
    if requested_mode == "DRIVE":
        return MAX_DRIVE_MINUTES
    return MAX_TRANSIT_MINUTES
