from __future__ import annotations

"""Route resolution, day clustering, and itinerary repair flow."""

from copy import deepcopy
from datetime import timedelta
from itertools import permutations
from typing import Dict, List, Sequence, Tuple

from search_providers import ProviderFailure

from .itinerary_validator import MAX_DRIVE_MINUTES, MAX_TRANSIT_MINUTES, MAX_WALK_MINUTES, validate_itinerary_days
from .planning_models import (
    BudgetPlan,
    DayPlanCandidate,
    Place,
    PlanningFailure,
    PlanningProfile,
    RouteEvaluation,
    SearchSession,
    ValidationIssue,
    build_day_label,
    combine_date_and_clock,
    compute_place_cost,
    format_clock,
    maps_search_url,
)

DAY_START_TIME = "09:00"
DAY_END_TIME = "21:00"
MEAL_DURATION_MINUTES = 90
ATTRACTION_STAY_MINUTES = 120
FINAL_BUFFER_MINUTES = 60


def estimate_transport_cost(mode: str, distance_meters: int) -> int:
    kilometers = max(distance_meters / 1000, 1)
    if mode == "TRANSIT":
        return int(35 + kilometers * 8)
    if mode == "DRIVE":
        return int(90 + kilometers * 25)
    return 0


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
        session.fail(last_no_result)
    raise PlanningFailure("provider_error", "Unable to resolve route.", search_meta=session.to_meta(), status_code=503)


def build_transport_modes(*, session: SearchSession, origin: Place, destination: Place) -> List[dict]:
    rows = []
    for requested_mode, label in [("TRANSIT", "Transit"), ("DRIVE", "Drive"), ("WALK", "Walk")]:
        try:
            route = resolve_route(session, origin["location"], destination["location"], requested_mode)
            rows.append(
                {
                    "name": label,
                    "durationMinutes": route.duration_minutes,
                    "cost": estimate_transport_cost(requested_mode, route.distance_meters),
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
                    "name": label,
                    "durationMinutes": 0,
                    "cost": 0,
                    "notes": "No route returned by Google Routes for this mode.",
                    "source": "google_routes",
                    "sourceUrl": destination.get("sourceUrl") or maps_search_url(destination["name"]),
                    "warnings": ["Route unavailable"],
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
    budget_plan: BudgetPlan,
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
    day_candidates: List[DayPlanCandidate] = []
    attraction_buckets = cluster_attractions_by_day(attractions, lodging, profile.trip_days, travel_time_matrix)
    used_food_ids: set[str] = set()
    remaining_budget = budget_plan.daily_flexible_budget * max(profile.trip_days, 1)

    for day_index, bucket in enumerate(attraction_buckets):
        food = choose_nearest_unused_food(
            bucket[-1] if bucket else lodging,
            foods,
            used_food_ids,
            travel_time_matrix,
        )
        if food.get("placeId"):
            used_food_ids.add(food["placeId"])
        day_start = first_day_start_time if day_index == 0 else DAY_START_TIME
        day_end = last_day_end_time if day_index == profile.trip_days - 1 else DAY_END_TIME
        day_budget = min(budget_plan.daily_flexible_budget, remaining_budget) if remaining_budget > 0 else 0
        candidate = create_day_candidate(
            profile=profile,
            lodging=lodging,
            attractions=bucket,
            food=food,
            session=session,
            day_index=day_index,
            day_budget=day_budget,
            travel_time_matrix=travel_time_matrix,
            day_start_time=day_start,
            day_end_time=day_end,
            remaining_budget=remaining_budget,
        )
        remaining_budget = max(remaining_budget - candidate.planned_spend, 0)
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


def cluster_attractions_by_day(
    attractions: Sequence[Place],
    lodging: Place,
    trip_days: int,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> List[List[Place]]:
    if not attractions:
        return [[] for _ in range(trip_days)]
    sorted_by_anchor = sorted(
        attractions,
        key=lambda place: (
            _route_minutes_between(lodging, place, travel_time_matrix),
            -float(place.get("rating") or 0),
        ),
    )
    day_count = max(trip_days, 1)
    target_sizes = _target_bucket_sizes(len(sorted_by_anchor), day_count)
    seeds = _pick_day_seeds(sorted_by_anchor, day_count, travel_time_matrix)
    buckets: List[List[Place]] = [[seed] for seed in seeds]
    remaining = [place for place in sorted_by_anchor if place.get("placeId") not in {seed.get("placeId") for seed in seeds}]

    for place in remaining:
        best_bucket_index = min(
            range(len(buckets)),
            key=lambda index: (
                len(buckets[index]) >= target_sizes[index],
                _route_minutes_to_bucket(place, buckets[index], travel_time_matrix),
                len(buckets[index]),
            ),
        )
        buckets[best_bucket_index].append(deepcopy(place))

    for bucket_index, bucket in enumerate(buckets):
        buckets[bucket_index] = order_bucket_places(bucket, lodging, travel_time_matrix)

    while len(buckets) < day_count:
        buckets.append([])
    return buckets[:day_count]


def _target_bucket_sizes(total_places: int, day_count: int) -> List[int]:
    base = total_places // day_count
    remainder = total_places % day_count
    return [base + (1 if index < remainder else 0) for index in range(day_count)]


def _pick_day_seeds(
    attractions: Sequence[Place],
    day_count: int,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> List[Place]:
    seeds: List[Place] = [deepcopy(attractions[0])]
    while len(seeds) < min(day_count, len(attractions)):
        candidate = max(
            attractions,
            key=lambda place: min(
                _route_minutes_between(place, seed, travel_time_matrix) for seed in seeds
            ),
        )
        if candidate.get("placeId") not in {seed.get("placeId") for seed in seeds}:
            seeds.append(deepcopy(candidate))
        else:
            break
    return seeds


def _route_minutes_to_bucket(
    place: Place,
    bucket: Sequence[Place],
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> float:
    if not bucket:
        return 0.0
    return sum(_route_minutes_between(place, existing, travel_time_matrix) for existing in bucket) / len(bucket)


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
    food: Place,
    session: SearchSession,
    day_index: int,
    day_budget: int,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
    day_start_time: str,
    day_end_time: str,
    remaining_budget: int,
) -> DayPlanCandidate:
    current_origin = lodging
    current_time = combine_date_and_clock(None, day_start_time)
    available_end_dt = combine_date_and_clock(None, day_end_time)
    items: List[dict] = []
    total_travel_minutes = 0
    total_stay_minutes = 0
    planned_spend = 0
    category_spend = {"transport": 0, "food": 0, "attraction": 0}

    sequence = [deepcopy(place) for place in attractions]
    if food:
        sequence.append(deepcopy(food))

    for place in sequence:
        segment_type = "food" if food and place.get("placeId") == food.get("placeId") else "attraction"
        requested_mode = "WALK" if segment_type == "food" else "TRANSIT"
        route = _lookup_route(current_origin, place, travel_time_matrix, session, requested_mode)
        if route.duration_minutes > _requested_mode_limit(requested_mode):
            continue
        arrive_time = current_time + timedelta(minutes=route.duration_minutes)
        stay_minutes = MEAL_DURATION_MINUTES if segment_type == "food" else ATTRACTION_STAY_MINUTES
        leave_time = arrive_time + timedelta(minutes=stay_minutes)

        transport_cost = estimate_transport_cost(route.requested_mode, route.distance_meters)
        place_cost = compute_place_cost(place, segment_type)
        estimated_spend = transport_cost + place_cost
        projected_return_route = None
        projected_return_cost = 0
        projected_end_time = leave_time
        if place.get("placeId") != lodging.get("placeId"):
            projected_return_route = _lookup_route(place, lodging, travel_time_matrix, session, "TRANSIT")
            projected_return_cost = estimate_transport_cost(projected_return_route.requested_mode, projected_return_route.distance_meters)
            projected_end_time = leave_time + timedelta(minutes=projected_return_route.duration_minutes)
        projected_spend = planned_spend + estimated_spend + projected_return_cost
        if items and day_budget and projected_spend > day_budget:
            break
        if items and projected_end_time > available_end_dt:
            break

        category_spend["transport"] += transport_cost
        category_spend[segment_type] += place_cost
        planned_spend += estimated_spend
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
                estimated_spend=estimated_spend,
                transport_cost=transport_cost,
                place_cost=place_cost,
            )
        )
        current_time = leave_time
        current_origin = place

    if current_origin.get("placeId") != lodging.get("placeId"):
        return_route = _lookup_route(current_origin, lodging, travel_time_matrix, session, "TRANSIT")
        current_time += timedelta(minutes=return_route.duration_minutes)
        total_travel_minutes += return_route.duration_minutes
        category_spend["transport"] += estimate_transport_cost(return_route.requested_mode, return_route.distance_meters)
        planned_spend += estimate_transport_cost(return_route.requested_mode, return_route.distance_meters)
        items.append(
            itinerary_item(
                title=f"Return to {lodging['name']}",
                origin_name=current_origin["name"],
                destination_name=lodging["name"],
                route=return_route,
                place=lodging,
                stay_minutes=0,
                lodging=lodging,
                arrive_time=current_time,
                leave_time=current_time,
                segment_type="transport",
                estimated_spend=estimate_transport_cost(return_route.requested_mode, return_route.distance_meters),
                transport_cost=estimate_transport_cost(return_route.requested_mode, return_route.distance_meters),
                place_cost=0,
            )
        )

    focus_names = [place["name"] for place in attractions[:2]]
    focus = " + ".join(focus_names) if focus_names else (food["name"] if food else lodging["name"])
    planned_end = format_clock(current_time)
    available_end = format_clock(available_end_dt)
    remaining_after_day = max(remaining_budget - planned_spend, 0)
    return DayPlanCandidate(
        date_label=build_day_label(day_index, profile.travel_dates),
        focus=focus,
        day_budget=day_budget,
        items=items,
        available_start_time=day_start_time,
        available_end_time=available_end,
        planned_end_time=planned_end,
        total_travel_minutes=total_travel_minutes,
        total_stay_minutes=total_stay_minutes,
        planned_spend=planned_spend,
        category_spend=category_spend,
        remaining_budget_after_day=remaining_after_day,
    )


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
    estimated_spend: int,
    transport_cost: int,
    place_cost: int,
) -> dict:
    base_distance = _distance_from_base(lodging, place, route, segment_type)
    return {
        "time": f"{format_clock(arrive_time)} - {format_clock(leave_time)}" if stay_minutes else format_clock(arrive_time),
        "title": title,
        "from": origin_name,
        "to": destination_name,
        "transport": route.mode_label,
        "requestedTransport": route.requested_mode,
        "resolvedTransport": route.resolved_mode,
        "travelMinutes": route.duration_minutes,
        "stayMinutes": stay_minutes,
        "mapsUrl": place.get("sourceUrl") or maps_search_url(title),
        "notes": place.get("reviewSummary") or "Selected for itinerary fit.",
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
        "estimatedSpend": estimated_spend,
        "transportCost": transport_cost,
        "placeCost": place_cost,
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
        for day in days:
            day.issues = [issue for issue in issues if issue.day_index == _index_for_day(days, day)]
        repair_count = 0
        for issue in issues:
            if issue.day_index is None:
                continue
            if issue.code in {"long_segment", "transport_fallback", "meal_too_far"}:
                repair_count += int(_repair_day_food(days[issue.day_index], lodging, foods, used_food_ids, session, travel_time_matrix))
            if issue.code in {"day_too_long", "budget_exceeded", "return_transport_not_reserved"}:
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
    if not day.items:
        return False
    dinner_item = next((item for item in reversed(day.items) if item.get("segmentType") == "food"), None)
    if dinner_item is None:
        return False
    anchor_item = next((item for item in reversed(day.items) if item.get("title") == dinner_item.get("from")), None)
    if anchor_item is None:
        return False
    anchor_place = next((food for food in foods if food.get("name") == anchor_item["title"]), lodging)
    replacement = min(
        [food for food in foods if food.get("placeId") != dinner_item.get("placeId") and food.get("placeId") not in used_food_ids]
        or list(foods),
        key=lambda food: _route_minutes_between(anchor_place, food, travel_time_matrix),
    )
    route = _lookup_route(anchor_place, replacement, travel_time_matrix, session, "WALK")
    arrive_dt = combine_date_and_clock(None, dinner_item["arriveTime"])
    leave_dt = arrive_dt + timedelta(minutes=int(dinner_item.get("stayMinutes") or MEAL_DURATION_MINUTES))
    day.items[day.items.index(dinner_item)] = itinerary_item(
        title=replacement["name"],
        origin_name=anchor_item["title"],
        destination_name=replacement["name"],
        route=route,
        place=replacement,
        stay_minutes=int(dinner_item.get("stayMinutes") or MEAL_DURATION_MINUTES),
        lodging=lodging,
        arrive_time=arrive_dt,
        leave_time=leave_dt,
        segment_type="food",
        estimated_spend=estimate_transport_cost(route.requested_mode, route.distance_meters) + compute_place_cost(replacement, "food"),
        transport_cost=estimate_transport_cost(route.requested_mode, route.distance_meters),
        place_cost=compute_place_cost(replacement, "food"),
    )
    if replacement.get("placeId"):
        used_food_ids.add(replacement["placeId"])
    return True


def _trim_day(day: DayPlanCandidate) -> bool:
    removable = [item for item in day.items if item.get("segmentType") in {"food", "attraction"}]
    if len(removable) <= 1:
        return False
    removed = removable[-1]
    day.items.remove(removed)
    day.planned_spend = max(day.planned_spend - int(removed.get("estimatedSpend") or 0), 0)
    segment_type = removed.get("segmentType") or "attraction"
    if segment_type in day.category_spend:
        day.category_spend[segment_type] = max(
            int(day.category_spend.get(segment_type, 0)) - int(removed.get("placeCost") or 0),
            0,
        )
    day.planned_end_time = day.items[-1].get("leaveTime", day.available_start_time)
    return True


def _index_for_day(days: Sequence[DayPlanCandidate], day: DayPlanCandidate) -> int:
    for index, current in enumerate(days):
        if current.date_label == day.date_label:
            return index
    return 0


def _route_minutes_between(
    origin: Place,
    destination: Place,
    travel_time_matrix: Dict[tuple, RouteEvaluation],
) -> int:
    key = (origin.get("placeId"), destination.get("placeId"))
    if key in travel_time_matrix:
        return travel_time_matrix[key].duration_minutes
    return 9999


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
