from __future__ import annotations

"""Route resolution, day balancing, and itinerary repair flow."""

from copy import deepcopy
from datetime import timedelta
from itertools import permutations
from typing import Dict, List, Sequence

from search_providers import ProviderFailure

from .itinerary_validator import MAX_DRIVE_MINUTES, MAX_TRANSIT_MINUTES, MAX_WALK_MINUTES, validate_itinerary_days
from .planning_models import (
    DayPlanCandidate,
    Place,
    PlanningFailure,
    PlanningProfile,
    RouteEvaluation,
    SearchSession,
    build_day_label,
    combine_date_and_clock,
    format_clock,
    maps_search_url,
)

DAY_START_TIME = "09:00"
DAY_END_TIME = "21:00"
MEAL_DURATION_MINUTES = 75
ATTRACTION_STAY_MINUTES = 105
TRANSITION_BUFFER_MINUTES = 20
FINAL_BUFFER_MINUTES = 60


def fetch_route_with_cache(session: SearchSession, origin: dict, destination: dict, travel_mode: str) -> dict:
    key = (
        round(origin.get("latitude", 0), 6),
        round(origin.get("longitude", 0), 6),
        round(destination.get("latitude", 0), 6),
        round(destination.get("longitude", 0), 6),
        travel_mode,
    )
    cached = session.route_cache.get(key)
    if cached is not None:
        return deepcopy(cached)
    route = session.registry.routes.compute_route(origin=origin, destination=destination, travel_mode=travel_mode)
    session.route_cache[key] = deepcopy(route)
    return route


def resolve_route(session: SearchSession, origin: dict, destination: dict, requested_mode: str) -> RouteEvaluation:
    fallback_order = {
        "TRANSIT": ["TRANSIT", "DRIVE", "WALK"],
        "DRIVE": ["DRIVE", "TRANSIT", "WALK"],
        "WALK": ["WALK", "TRANSIT", "DRIVE"],
    }.get(requested_mode, [requested_mode, "TRANSIT", "WALK"])
    last_no_result: ProviderFailure | None = None
    for candidate_mode in fallback_order:
        try:
            route = fetch_route_with_cache(session, origin, destination, candidate_mode)
            session.record_success(
                "google_routes",
                {
                    "requestedMode": requested_mode,
                    "resolvedMode": candidate_mode,
                    "distanceMeters": route["distanceMeters"],
                },
            )
            return RouteEvaluation(
                requested_mode=requested_mode,
                resolved_mode=candidate_mode,
                mode_label=route["modeLabel"],
                duration_minutes=route["durationMinutes"],
                distance_meters=route["distanceMeters"],
                summary=route["summary"],
                source=route["source"],
                warnings=route.get("warnings", []),
            )
        except ProviderFailure as failure:
            if failure.code == "no_results":
                session.record_error(failure)
                last_no_result = failure
                continue
            session.fail(failure)
    if last_no_result is not None:
        raise PlanningFailure(
            last_no_result.code,
            last_no_result.message,
            search_meta=session.to_meta(),
            status_code=422,
        )
    raise PlanningFailure("provider_error", "無法取得路線資料。", search_meta=session.to_meta(), status_code=503)


def build_transport_modes(*, session: SearchSession, origin: Place, destination: Place) -> List[dict]:
    rows = []
    label_map = {"TRANSIT": "大眾運輸", "DRIVE": "開車", "WALK": "步行"}
    for requested_mode in ["TRANSIT", "DRIVE", "WALK"]:
        try:
            route = resolve_route(session, origin["location"], destination["location"], requested_mode)
            rows.append(
                {
                    "name": label_map[requested_mode],
                    "durationMinutes": route.duration_minutes,
                    "notes": route.summary,
                    "source": route.source,
                    "sourceUrl": destination.get("sourceUrl") or maps_search_url(destination["name"]),
                    "warnings": route.warnings,
                    "availability": "available",
                    "requestedMode": route.requested_mode,
                    "resolvedMode": route.resolved_mode,
                }
            )
        except PlanningFailure as failure:
            if failure.code != "no_results":
                raise
            rows.append(
                {
                    "name": label_map[requested_mode],
                    "durationMinutes": 0,
                    "notes": "目前無法取得這種交通方式的路線。",
                    "source": "google_routes",
                    "sourceUrl": destination.get("sourceUrl") or maps_search_url(destination["name"]),
                    "warnings": ["路線不可用"],
                    "availability": "unavailable",
                    "requestedMode": requested_mode,
                    "resolvedMode": "",
                }
            )
    return rows


def build_travel_time_matrix(
    places: Sequence[Place],
    session: SearchSession,
    mode: str = "TRANSIT",
) -> Dict[tuple, RouteEvaluation]:
    matrix: Dict[tuple, RouteEvaluation] = {}
    for origin in places:
        for destination in places:
            if origin.get("placeId") == destination.get("placeId"):
                continue
            key = (origin.get("placeId"), destination.get("placeId"))
            try:
                matrix[key] = resolve_route(session, origin["location"], destination["location"], mode)
            except PlanningFailure as failure:
                if failure.code != "no_results":
                    raise
    return matrix


def build_itinerary_days(
    *,
    profile: PlanningProfile,
    lodging: Place,
    attractions: List[Place],
    foods: List[Place],
    session: SearchSession,
    first_day_start_time: str = DAY_START_TIME,
    last_day_end_time: str = DAY_END_TIME,
) -> List[dict]:
    all_places = [lodging] + list(attractions) + list(foods)
    travel_time_matrix = build_travel_time_matrix(all_places, session)
    session.note(
        "travelTimeMatrixSample",
        {
            f"{origin}->{destination}": route.duration_minutes
            for (origin, destination), route in list(travel_time_matrix.items())[:6]
        },
    )

    day_windows = build_day_windows(profile.trip_days, first_day_start_time, last_day_end_time)
    target_sizes = build_day_attraction_targets(len(attractions), day_windows)
    attraction_buckets = distribute_attractions_by_day(attractions, lodging, target_sizes, travel_time_matrix)

    day_candidates: List[DayPlanCandidate] = []
    used_food_ids: set[str] = set()
    for day_index, bucket in enumerate(attraction_buckets):
        lunch_food, dinner_food = choose_day_meals(
            attractions=bucket,
            lodging=lodging,
            foods=foods,
            used_food_ids=used_food_ids,
            travel_time_matrix=travel_time_matrix,
        )
        candidate = create_day_candidate(
            profile=profile,
            lodging=lodging,
            attractions=bucket,
            lunch_food=lunch_food,
            dinner_food=dinner_food,
            session=session,
            day_index=day_index,
            travel_time_matrix=travel_time_matrix,
            day_start_time=day_windows[day_index]["start"],
            day_end_time=day_windows[day_index]["end"],
        )
        day_candidates.append(candidate)

    repaired = repair_itinerary_days(
        day_candidates=day_candidates,
        lodging=lodging,
        foods=foods,
        used_food_ids=used_food_ids,
        session=session,
        travel_time_matrix=travel_time_matrix,
    )
    session.record_validation([issue for day in repaired for issue in day.issues])
    return [day.to_payload() for day in repaired]


def build_day_windows(trip_days: int, first_day_start_time: str, last_day_end_time: str) -> List[dict]:
    windows = []
    for day_index in range(trip_days):
        windows.append(
            {
                "start": first_day_start_time if day_index == 0 else DAY_START_TIME,
                "end": last_day_end_time if day_index == trip_days - 1 else DAY_END_TIME,
            }
        )
    return windows


def build_day_attraction_targets(total_attractions: int, day_windows: Sequence[dict]) -> List[int]:
    capacities = []
    for window in day_windows:
        start = combine_date_and_clock(None, window["start"])
        end = combine_date_and_clock(None, window["end"])
        available_hours = max((end - start).total_seconds() / 3600, 0)
        capacities.append(1 if available_hours < 8 else 2)

    targets = [0 for _ in capacities]
    remaining = total_attractions

    # 先讓每一天至少有一個主要景點，再依照可用時段補第二個。
    for index, capacity in enumerate(capacities):
        if remaining <= 0 or capacity <= 0:
            continue
        targets[index] += 1
        remaining -= 1

    while remaining > 0:
        candidate_indexes = [idx for idx, capacity in enumerate(capacities) if targets[idx] < capacity]
        if not candidate_indexes:
            break
        best_index = min(candidate_indexes, key=lambda idx: (targets[idx], idx))
        targets[best_index] += 1
        remaining -= 1
    return targets


def distribute_attractions_by_day(
    attractions: Sequence[Place],
    lodging: Place,
    target_sizes: Sequence[int],
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> List[List[Place]]:
    day_count = len(target_sizes)
    if day_count == 0:
        return []
    if not attractions:
        return [[] for _ in range(day_count)]

    ordered = sorted(
        attractions,
        key=lambda place: (
            _route_minutes_between(lodging, place, travel_time_matrix),
            -float(place.get("rating") or 0),
        ),
    )

    buckets: List[List[Place]] = [[] for _ in range(day_count)]
    cursor = 0
    for day_index, target_size in enumerate(target_sizes):
        for _ in range(target_size):
            if cursor >= len(ordered):
                break
            buckets[day_index].append(deepcopy(ordered[cursor]))
            cursor += 1

    while cursor < len(ordered):
        best_bucket = min(
            range(day_count),
            key=lambda idx: (
                len(buckets[idx]),
                _route_minutes_to_bucket(ordered[cursor], buckets[idx], travel_time_matrix),
                idx,
            ),
        )
        buckets[best_bucket].append(deepcopy(ordered[cursor]))
        cursor += 1

    for bucket_index, bucket in enumerate(buckets):
        buckets[bucket_index] = order_bucket_places(bucket, lodging, travel_time_matrix)
    return buckets


def order_bucket_places(
    bucket: Sequence[Place],
    lodging: Place,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> List[Place]:
    if len(bucket) <= 2:
        return sorted(
            [deepcopy(place) for place in bucket],
            key=lambda place: _route_minutes_between(lodging, place, travel_time_matrix),
        )

    best_order = None
    best_score = float("inf")
    for candidate_order in permutations(bucket):
        score = _route_minutes_between(lodging, candidate_order[0], travel_time_matrix)
        for left, right in zip(candidate_order, candidate_order[1:]):
            score += _route_minutes_between(left, right, travel_time_matrix)
        if score < best_score:
            best_score = score
            best_order = candidate_order
    return [deepcopy(place) for place in (best_order or bucket)]


def choose_day_meals(
    *,
    attractions: Sequence[Place],
    lodging: Place,
    foods: Sequence[Place],
    used_food_ids: set[str],
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> tuple[Place, Place]:
    lunch_anchor = attractions[0] if attractions else lodging
    lunch_food = choose_nearest_unused_food(lunch_anchor, foods, used_food_ids, travel_time_matrix)
    if lunch_food.get("placeId"):
        used_food_ids.add(lunch_food["placeId"])

    dinner_anchor = attractions[-1] if attractions else lunch_food
    dinner_food = choose_nearest_unused_food(dinner_anchor, foods, used_food_ids, travel_time_matrix)
    if dinner_food.get("placeId"):
        used_food_ids.add(dinner_food["placeId"])

    return lunch_food, dinner_food


def choose_nearest_unused_food(
    anchor: Place,
    foods: Sequence[Place],
    used_food_ids: set[str],
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> Place:
    candidates = [food for food in foods if food.get("placeId") not in used_food_ids] or list(foods)
    return deepcopy(
        min(
            candidates,
            key=lambda food: (
                _route_minutes_between(anchor, food, travel_time_matrix),
                -float(food.get("rating") or 0),
            ),
        )
    )


def create_day_candidate(
    *,
    profile: PlanningProfile,
    lodging: Place,
    attractions: Sequence[Place],
    lunch_food: Place,
    dinner_food: Place,
    session: SearchSession,
    day_index: int,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
    day_start_time: str,
    day_end_time: str,
) -> DayPlanCandidate:
    current_origin = lodging
    current_time = combine_date_and_clock(None, day_start_time)
    available_end_dt = combine_date_and_clock(None, day_end_time)
    items: List[dict] = []
    total_travel_minutes = 0
    total_stay_minutes = 0

    sequence = build_day_sequence(attractions, lunch_food, dinner_food)

    for sequence_index, entry in enumerate(sequence):
        place = entry["place"]
        segment_type = entry["segmentType"]
        requested_mode = "WALK" if segment_type == "food" else "TRANSIT"
        route = _lookup_route(current_origin, place, travel_time_matrix, session, requested_mode)
        if route.duration_minutes > _requested_mode_limit(requested_mode):
            continue

        arrive_time = current_time + timedelta(minutes=route.duration_minutes)
        stay_minutes = MEAL_DURATION_MINUTES if segment_type == "food" else ATTRACTION_STAY_MINUTES
        leave_time = arrive_time + timedelta(minutes=stay_minutes)
        transition_buffer = timedelta(minutes=TRANSITION_BUFFER_MINUTES if sequence_index < len(sequence) - 1 else 0)

        projected_end_time = leave_time + transition_buffer
        if place.get("placeId") != lodging.get("placeId"):
            projected_return_route = _lookup_route(place, lodging, travel_time_matrix, session, "TRANSIT")
            projected_end_time += timedelta(minutes=projected_return_route.duration_minutes)

        if items and projected_end_time > available_end_dt:
            break

        total_travel_minutes += route.duration_minutes
        total_stay_minutes += stay_minutes
        items.append(
            itinerary_item(
                title=place["name"],
                origin_name=current_origin["name"],
                destination_name=place["name"],
                route=route,
                place=place,
                stay_minutes=stay_minutes,
                lodging=lodging,
                arrive_time=arrive_time,
                leave_time=leave_time,
                segment_type=segment_type,
            )
        )
        current_time = leave_time + transition_buffer
        current_origin = place

    if current_origin.get("placeId") != lodging.get("placeId"):
        return_route = _lookup_route(current_origin, lodging, travel_time_matrix, session, "TRANSIT")
        current_time += timedelta(minutes=return_route.duration_minutes)
        total_travel_minutes += return_route.duration_minutes
        items.append(
            itinerary_item(
                title=f"返回住宿：{lodging['name']}",
                origin_name=current_origin["name"],
                destination_name=lodging["name"],
                route=return_route,
                place=lodging,
                stay_minutes=0,
                lodging=lodging,
                arrive_time=current_time,
                leave_time=current_time,
                segment_type="transport",
            )
        )

    focus_names = [place["name"] for place in attractions[:2]]
    focus = "、".join(focus_names) if focus_names else lodging["name"]
    planned_end = format_clock(current_time)
    available_end = format_clock(available_end_dt)
    return DayPlanCandidate(
        date_label=build_day_label(day_index, profile.travel_dates),
        focus=focus,
        items=items,
        available_start_time=day_start_time,
        available_end_time=available_end,
        planned_end_time=planned_end,
        total_travel_minutes=total_travel_minutes,
        total_stay_minutes=total_stay_minutes,
    )


def build_day_sequence(attractions: Sequence[Place], lunch_food: Place, dinner_food: Place) -> List[dict]:
    sequence: List[dict] = []
    if len(attractions) >= 2:
        sequence.extend(
            [
                {"place": deepcopy(attractions[0]), "segmentType": "attraction"},
                {"place": deepcopy(lunch_food), "segmentType": "food"},
                {"place": deepcopy(attractions[1]), "segmentType": "attraction"},
                {"place": deepcopy(dinner_food), "segmentType": "food"},
            ]
        )
    elif len(attractions) == 1:
        sequence.extend(
            [
                {"place": deepcopy(lunch_food), "segmentType": "food"},
                {"place": deepcopy(attractions[0]), "segmentType": "attraction"},
                {"place": deepcopy(dinner_food), "segmentType": "food"},
            ]
        )
    else:
        sequence.extend(
            [
                {"place": deepcopy(lunch_food), "segmentType": "food"},
                {"place": deepcopy(dinner_food), "segmentType": "food"},
            ]
        )
    return sequence


def itinerary_item(
    *,
    title: str,
    origin_name: str,
    destination_name: str,
    route: RouteEvaluation,
    place: Place,
    stay_minutes: int,
    lodging: Place,
    arrive_time,
    leave_time,
    segment_type: str,
) -> dict:
    base_distance = _distance_from_base(lodging, place, route, segment_type)
    return {
        "time": f"{format_clock(arrive_time)} - {format_clock(leave_time)}" if stay_minutes else format_clock(arrive_time),
        "title": title,
        "from": origin_name,
        "to": destination_name,
        "transport": localize_mode_label(route.mode_label),
        "requestedTransport": route.requested_mode,
        "resolvedTransport": route.resolved_mode,
        "travelMinutes": route.duration_minutes,
        "stayMinutes": stay_minutes,
        "mapsUrl": place.get("sourceUrl") or maps_search_url(title),
        "notes": place.get("reviewSummary") or "此站與整體動線相容。",
        "placeId": place.get("placeId"),
        "evidence": place.get("reasonSelected") or place.get("reviewSummary") or "",
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl") or maps_search_url(title),
        "address": place.get("address", ""),
        "rating": place.get("rating"),
        "distanceFromBaseMeters": base_distance,
        "route": route.to_payload(),
        "arriveTime": format_clock(arrive_time),
        "leaveTime": format_clock(leave_time),
        "travelFromPrevious": {
            "from": origin_name,
            "durationMinutes": route.duration_minutes,
            "distanceMeters": route.distance_meters,
            "mode": route.resolved_mode,
        },
        "segmentType": segment_type,
    }


def repair_itinerary_days(
    *,
    day_candidates: List[DayPlanCandidate],
    lodging: Place,
    foods: Sequence[Place],
    used_food_ids: set[str],
    session: SearchSession,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> List[DayPlanCandidate]:
    days = [deepcopy(day) for day in day_candidates]
    for _ in range(2):
        payload_days = [day.to_payload() for day in days]
        issues = validate_itinerary_days(payload_days)
        for day_index, day in enumerate(days):
            day.issues = [issue for issue in issues if issue.day_index == day_index]

        repair_count = 0
        for issue in issues:
            if issue.day_index is None:
                continue
            if issue.code in {"long_segment", "transport_fallback", "meal_too_far"}:
                repair_count += int(_repair_day_food(days[issue.day_index], lodging, foods, used_food_ids, session, travel_time_matrix))
            if issue.code in {"day_too_long", "return_transport_not_reserved", "day_overpacked", "day_too_scattered"}:
                repair_count += int(_trim_day(days[issue.day_index]))
        if repair_count == 0:
            break

    final_payload_days = [day.to_payload() for day in days]
    final_issues = validate_itinerary_days(final_payload_days)
    for day_index, day in enumerate(days):
        day.issues = [issue for issue in final_issues if issue.day_index == day_index]
    return days


def _repair_day_food(
    day: DayPlanCandidate,
    lodging: Place,
    foods: Sequence[Place],
    used_food_ids: set[str],
    session: SearchSession,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> bool:
    food_items = [item for item in day.items if item.get("segmentType") == "food"]
    if not food_items:
        return False
    target_item = food_items[-1]
    anchor_title = target_item.get("from")
    anchor_place = next((food for food in foods if food.get("name") == anchor_title), lodging)
    replacement = min(
        [food for food in foods if food.get("placeId") != target_item.get("placeId") and food.get("placeId") not in used_food_ids]
        or list(foods),
        key=lambda food: _route_minutes_between(anchor_place, food, travel_time_matrix),
    )
    route = _lookup_route(anchor_place, replacement, travel_time_matrix, session, "WALK")
    arrive_dt = combine_date_and_clock(None, target_item["arriveTime"])
    leave_dt = arrive_dt + timedelta(minutes=int(target_item.get("stayMinutes") or MEAL_DURATION_MINUTES))
    day.items[day.items.index(target_item)] = itinerary_item(
        title=replacement["name"],
        origin_name=anchor_place["name"],
        destination_name=replacement["name"],
        route=route,
        place=replacement,
        stay_minutes=int(target_item.get("stayMinutes") or MEAL_DURATION_MINUTES),
        lodging=lodging,
        arrive_time=arrive_dt,
        leave_time=leave_dt,
        segment_type="food",
    )
    if replacement.get("placeId"):
        used_food_ids.add(replacement["placeId"])
    return True


def _trim_day(day: DayPlanCandidate) -> bool:
    removable = [item for item in day.items if item.get("segmentType") == "attraction"]
    if not removable:
        return False
    removed = removable[-1]
    day.items.remove(removed)
    last_real_stop = next((item for item in reversed(day.items) if item.get("segmentType") != "transport"), None)
    if last_real_stop:
        day.planned_end_time = last_real_stop.get("leaveTime", day.available_start_time)
    return True


def _route_minutes_between(
    origin: Place,
    destination: Place,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> int:
    key = (origin.get("placeId"), destination.get("placeId"))
    if key in travel_time_matrix:
        return travel_time_matrix[key].duration_minutes
    return 9999


def _route_minutes_to_bucket(
    place: Place,
    bucket: Sequence[Place],
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> float:
    if not bucket:
        return 0.0
    return sum(_route_minutes_between(place, existing, travel_time_matrix) for existing in bucket) / len(bucket)


def _distance_from_base(
    lodging: Place,
    place: Place,
    route: RouteEvaluation,
    segment_type: str,
) -> int:
    if segment_type == "transport":
        return 0
    if place.get("placeId") == lodging.get("placeId"):
        return 0
    return int(route.distance_meters if route.distance_meters else 0)


def _lookup_route(
    origin: Place,
    destination: Place,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
    session: SearchSession,
    requested_mode: str,
) -> RouteEvaluation:
    key = (origin.get("placeId"), destination.get("placeId"))
    route = travel_time_matrix.get(key)
    if route:
        return route
    return resolve_route(session, origin["location"], destination["location"], requested_mode)


def _requested_mode_limit(requested_mode: str) -> int:
    if requested_mode == "WALK":
        return MAX_WALK_MINUTES
    if requested_mode == "DRIVE":
        return MAX_DRIVE_MINUTES
    return MAX_TRANSIT_MINUTES


def localize_mode_label(mode_label: str) -> str:
    return {
        "Transit": "大眾運輸",
        "Drive": "開車",
        "Walk": "步行",
    }.get(mode_label, mode_label)
