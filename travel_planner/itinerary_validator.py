from __future__ import annotations  # 允許前向型別提示

"""Validation rules that keep generated itineraries geographically coherent."""  # 檢查行程是否合理

from collections import Counter
from typing import Iterable, List, Optional

from .planning_models import ValidationIssue


MAX_TRANSIT_MINUTES = 75  # 大眾運輸可接受上限
MAX_WALK_MINUTES = 30  # 步行可接受上限
MAX_DRIVE_MINUTES = 60  # 開車可接受上限


def validate_itinerary_days(days: List[dict]) -> List[ValidationIssue]:
    # Validation is intentionally conservative: flag likely issues without blocking all output.
    issues: List[ValidationIssue] = []
    issues.extend(_find_duplicate_places(days))
    issues.extend(_find_long_segments(days))
    issues.extend(_find_transport_fallbacks(days))
    issues.extend(_find_backtracking(days))
    return issues


def _find_duplicate_places(days: Iterable[dict]) -> List[ValidationIssue]:
    place_rows = []  # 蒐集所有出現過的 placeId
    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.get("items", [])):
            place_id = item.get("placeId")
            if place_id:
                place_rows.append((place_id, day_index, item_index, item.get("title", "")))
    counts = Counter(row[0] for row in place_rows)
    issues: List[ValidationIssue] = []  # 收集超時移動問題
    for place_id, day_index, item_index, title in place_rows:
        if counts[place_id] > 1:
            issues.append(
                ValidationIssue(
                    code="duplicate_place",
                    severity="error",
                    message=f"{title} 被安排在多天行程中。",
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
                        message=f"{item.get('title', '景點')} 前往時間過長（{minutes} 分鐘）。",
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
                severity = "warning"  # 一般 fallback 先視為警告
                if requested == "TRANSIT" and resolved == "WALK" and int(item.get("travelMinutes") or 0) > 20:
                    severity = "error"
                issues.append(
                    ValidationIssue(
                        code="transport_fallback",
                        severity=severity,
                        message=f"{item.get('title', '景點')} 改以 {resolved} 取代原本的 {requested}。",
                        day_index=day_index,
                        item_index=item_index,
                        place_id=item.get("placeId"),
                    )
                )
    return issues


def _find_backtracking(days: Iterable[dict]) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []  # 收集明顯折返路線問題
    for day_index, day in enumerate(days):
        distances = [int(item.get("distanceFromBaseMeters") or 0) for item in day.get("items", [])]
        if len(distances) < 3:
            continue
        # The day likely zig-zags if it moves far out, returns inward, then goes far out again.
        for first, second, third in zip(distances, distances[1:], distances[2:]):
            if first > second * 1.6 and third > second * 1.6:
                issues.append(
                    ValidationIssue(
                        code="backtracking_route",
                        severity="warning",
                        message="同一天的動線疑似出現折返。",
                        day_index=day_index,
                    )
                )
                break
    return issues


def _mode_limit(requested_mode: Optional[str]) -> int:
    if requested_mode == "WALK":
        return MAX_WALK_MINUTES
    if requested_mode == "DRIVE":
        return MAX_DRIVE_MINUTES
    return MAX_TRANSIT_MINUTES
