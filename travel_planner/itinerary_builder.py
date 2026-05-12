from __future__ import annotations  # 允許前向型別提示

"""Route resolution, day clustering, and itinerary repair flow."""  # 排日程、分群與修復路線問題

from copy import deepcopy
from itertools import permutations
from typing import Iterable, List, Sequence, Tuple

from search_providers import ProviderFailure

from .itinerary_validator import validate_itinerary_days
from .planning_models import (
    DayPlanCandidate,
    Place,
    PlanningFailure,
    PlanningProfile,
    RouteEvaluation,
    SearchSession,
    ValidationIssue,
    approximate_distance_meters,
    build_day_label,
    maps_search_url,
)


def estimate_transport_cost(mode: str, distance_meters: int) -> int:
    kilometers = max(distance_meters / 1000, 1)  # 至少以 1 公里起算，避免估價過低
    if mode == "TRANSIT":
        return int(35 + kilometers * 8)
    if mode == "DRIVE":
        return int(90 + kilometers * 25)
    return 0


def fetch_route_with_cache(session: SearchSession, origin: dict, destination: dict, travel_mode: str) -> dict:
    # Cache route lookups because the same legs can be revisited during validation and repair.
    key = (
        round(origin.get("latitude", 0), 6),
        round(origin.get("longitude", 0), 6),
        round(destination.get("latitude", 0), 6),
        round(destination.get("longitude", 0), 6),
        travel_mode,
    )
    cached = session.route_cache.get(key)  # 先看同一路段是否已查過
    if cached is not None:
        return deepcopy(cached)
    route = session.registry.routes.compute_route(origin=origin, destination=destination, travel_mode=travel_mode)  # 沒快取才真正打 API
    session.route_cache[key] = deepcopy(route)
    return route


def resolve_route(session: SearchSession, origin: dict, destination: dict, requested_mode: str) -> RouteEvaluation:
    # Try the requested mode first, then fall back so the planner can still produce a usable plan.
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
    raise PlanningFailure("provider_error", "無法計算路線。", search_meta=session.to_meta(), status_code=503)


def build_transport_modes(*, session: SearchSession, origin: Place, destination: Place) -> List[dict]:
    rows = []  # 給前端交通比較卡片用的資料列
    for requested_mode, label in [("TRANSIT", "大眾運輸"), ("DRIVE", "開車"), ("WALK", "步行")]:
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
        except PlanningFailure:
            raise
    return rows


def build_itinerary_days(
    *,
    profile: PlanningProfile,
    lodging: Place,
    attractions: List[Place],
    foods: List[Place],
    session: SearchSession,
) -> List[dict]:
    # Build day candidates first, then run a repair pass informed by validator findings.
    day_budget = max(profile.budget // max(profile.trip_days, 1), 1)  # 平均拆成每天可用預算
    attraction_buckets = cluster_attractions_by_day(attractions, lodging, profile.trip_days)  # 先把景點分到每天
    day_candidates: List[DayPlanCandidate] = []
    used_food_ids: set[str] = set()

    for day_index, bucket in enumerate(attraction_buckets):
        food = choose_nearest_unused_food(bucket[-1] if bucket else lodging, foods, used_food_ids)  # 每天尾端配最近且未用過的餐廳
        if food.get("placeId"):
            used_food_ids.add(food["placeId"])
        candidate = create_day_candidate(
            profile=profile,
            lodging=lodging,
            attractions=bucket,
            food=food,
            session=session,
            day_index=day_index,
            day_budget=day_budget,
        )
        day_candidates.append(candidate)

    repaired = repair_itinerary_days(
        day_candidates=day_candidates,
        lodging=lodging,
        foods=foods,
        used_food_ids=used_food_ids,
        session=session,
    )
    session.record_validation([issue for day in repaired for issue in day.issues])
    return [day.to_payload() for day in repaired]


def cluster_attractions_by_day(attractions: Sequence[Place], lodging: Place, trip_days: int) -> List[List[Place]]:
    # Group nearby attractions so each day stays geographically coherent.
    if not attractions:
        return [[] for _ in range(trip_days)]
    sorted_by_anchor = sorted(  # 先依離住宿遠近排序，讓分群更穩定
        attractions,
        key=lambda place: (
            approximate_distance_meters(lodging["location"], place["location"]),
            -float(place.get("rating") or 0),
        ),
    )
    day_count = max(trip_days, 1)
    target_sizes = _target_bucket_sizes(len(sorted_by_anchor), day_count)

    seeds = _pick_day_seeds(sorted_by_anchor, day_count)  # 先選每天的代表中心點
    buckets: List[List[Place]] = [[seed] for seed in seeds]  # 每個 seed 先自成一桶
    remaining = [place for place in sorted_by_anchor if place.get("placeId") not in {seed.get("placeId") for seed in seeds}]

    for place in remaining:
        best_bucket_index = min(
            range(len(buckets)),
            key=lambda index: (
                len(buckets[index]) >= target_sizes[index],
                _distance_to_bucket(place, buckets[index]),
                len(buckets[index]),
            ),
        )
        buckets[best_bucket_index].append(deepcopy(place))

    for bucket_index, bucket in enumerate(buckets):
        buckets[bucket_index] = order_bucket_places(bucket, lodging)

    while len(buckets) < day_count:
        buckets.append([])
    return buckets[:day_count]


def _target_bucket_sizes(total_places: int, day_count: int) -> List[int]:
    base = total_places // day_count
    remainder = total_places % day_count
    return [base + (1 if index < remainder else 0) for index in range(day_count)]


def _pick_day_seeds(attractions: Sequence[Place], day_count: int) -> List[Place]:
    seeds: List[Place] = [deepcopy(attractions[0])]
    while len(seeds) < min(day_count, len(attractions)):
        candidate = max(
            attractions,
            key=lambda place: min(
                approximate_distance_meters(place["location"], seed["location"]) for seed in seeds
            ),
        )
        if candidate.get("placeId") not in {seed.get("placeId") for seed in seeds}:
            seeds.append(deepcopy(candidate))
        else:
            break
    return seeds


def _distance_to_bucket(place: Place, bucket: Sequence[Place]) -> float:
    if not bucket:
        return 0.0
    return sum(approximate_distance_meters(place["location"], existing["location"]) for existing in bucket) / len(bucket)


def order_bucket_places(bucket: Sequence[Place], lodging: Place) -> List[Place]:
    # For small buckets, brute-force the visiting order to reduce zig-zagging.
    if len(bucket) <= 2:
        return sorted(
            [deepcopy(place) for place in bucket],
            key=lambda place: approximate_distance_meters(lodging["location"], place["location"]),
        )
    best_order = None
    best_score = float("inf")
    for candidate_order in permutations(bucket):
        score = approximate_distance_meters(lodging["location"], candidate_order[0]["location"])
        for left, right in zip(candidate_order, candidate_order[1:]):
            score += approximate_distance_meters(left["location"], right["location"])
        if score < best_score:
            best_score = score
            best_order = candidate_order
    return [deepcopy(place) for place in (best_order or bucket)]


def choose_nearest_unused_food(anchor: Place, foods: Sequence[Place], used_food_ids: set[str]) -> Place:
    candidates = [food for food in foods if food.get("placeId") not in used_food_ids] or list(foods)  # 優先挑還沒用過的餐廳
    return deepcopy(
        min(
            candidates,
            key=lambda food: (
                approximate_distance_meters(anchor["location"], food["location"]),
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
) -> DayPlanCandidate:
    # Turn one attraction bucket plus one meal stop into a frontend-ready day plan skeleton.
    places = [deepcopy(place) for place in attractions]
    if food:
        places.append(deepcopy(food))
    current_origin = lodging  # 每一段交通的起點，初始為住宿
    items: List[dict] = []  # 當天每個行程 item
    times = ["09:00", "13:00", "18:00", "20:00"]
    requested_modes = ["TRANSIT", "TRANSIT", "WALK", "WALK"]

    for item_index, place in enumerate(places):
        route = resolve_route(
            session,
            current_origin["location"],
            place["location"],
            requested_modes[min(item_index, len(requested_modes) - 1)],
        )
        items.append(
            itinerary_item(
                time=times[min(item_index, len(times) - 1)],
                title=place["name"],
                origin_name=current_origin["name"],
                destination_name=place["name"],
                route=route,
                place=place,
                stay_minutes=90 if item_index == len(places) - 1 else 120,
                lodging=lodging,
            )
        )
        current_origin = place  # 下一段路線從這個地點出發

    focus_names = [place["name"] for place in attractions[:2]]
    focus = " + ".join(focus_names) if focus_names else food["name"]
    return DayPlanCandidate(
        date_label=build_day_label(day_index, profile.travel_dates),
        focus=focus,
        day_budget=day_budget,
        items=items,
    )


def itinerary_item(
    *,
    time: str,
    title: str,
    origin_name: str,
    destination_name: str,
    route: RouteEvaluation,
    place: Place,
    stay_minutes: int,
    lodging: Place,
) -> dict:
    return {
        "time": time,
        "title": title,
        "from": origin_name,
        "to": destination_name,
        "transport": route.mode_label,
        "requestedTransport": route.requested_mode,
        "resolvedTransport": route.resolved_mode,
        "travelMinutes": route.duration_minutes,
        "stayMinutes": stay_minutes,
        "mapsUrl": place.get("sourceUrl") or maps_search_url(title),
        "notes": place.get("reviewSummary") or "依照評分、位置與公開資訊納入行程。",
        "placeId": place.get("placeId"),
        "evidence": place.get("reasonSelected") or place.get("reviewSummary") or "",
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl") or maps_search_url(title),
        "address": place.get("address", ""),
        "rating": place.get("rating"),
        "distanceFromBaseMeters": int(approximate_distance_meters(lodging["location"], place["location"])),
        "route": route.to_payload(),
    }


def repair_itinerary_days(
    *,
    day_candidates: List[DayPlanCandidate],
    lodging: Place,
    foods: Sequence[Place],
    used_food_ids: set[str],
    session: SearchSession,
) -> List[DayPlanCandidate]:
    # Re-run validation after small repairs so the output carries the remaining issues honestly.
    days = [deepcopy(day) for day in day_candidates]  # 修復流程不要直接改到原始候選
    for _ in range(2):
        payload_days = [day.to_payload() for day in days]
        issues = validate_itinerary_days(payload_days)  # 每輪先看目前行程有哪些問題
        for day in days:
            day.issues = [issue for issue in issues if issue.day_index == _index_for_day(days, day)]
        repair_count = 0
        for issue in issues:
            if issue.code in {"long_segment", "transport_fallback"} and issue.day_index is not None:
                changed = _repair_day_food(days[issue.day_index], lodging, foods, used_food_ids, session)  # 目前主要透過替換餐廳來修復
                repair_count += int(changed)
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
) -> bool:
    if not day.items:
        return False
    dinner_item = day.items[-1]
    last_anchor_name = dinner_item.get("from")
    anchor_item = next((item for item in reversed(day.items[:-1]) if item.get("title") == last_anchor_name), None)
    if anchor_item is None:
        return False
    anchor_location = {"latitude": None, "longitude": None}
    for food in foods:
        if food.get("name") == anchor_item["title"]:
            anchor_location = food["location"]
            break
    if anchor_location["latitude"] is None:
        anchor_location = lodging["location"]
    current_place_id = dinner_item.get("placeId")
    replacement = min(
        [food for food in foods if food.get("placeId") != current_place_id and food.get("placeId") not in used_food_ids] or list(foods),
        key=lambda food: approximate_distance_meters(anchor_location, food["location"]),
    )
    route = resolve_route(session, anchor_location, replacement["location"], "WALK")
    day.items[-1] = itinerary_item(
        time=dinner_item["time"],
        title=replacement["name"],
        origin_name=anchor_item["title"],
        destination_name=replacement["name"],
        route=route,
        place=replacement,
        stay_minutes=dinner_item["stayMinutes"],
        lodging=lodging,
    )
    if replacement.get("placeId"):
        used_food_ids.add(replacement["placeId"])
    return True


def _index_for_day(days: Sequence[DayPlanCandidate], day: DayPlanCandidate) -> int:
    for index, current in enumerate(days):
        if current.date_label == day.date_label:
            return index
    return 0
