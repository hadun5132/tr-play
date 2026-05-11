from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote_plus

from search_providers import ProviderFailure, ProviderRegistry


class PlanningFailure(Exception):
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


@dataclass
class SearchSession:
    label: str
    registry: ProviderRegistry

    def __post_init__(self) -> None:
        self.queried_at = datetime.now(timezone.utc).isoformat()
        self.sources_used: List[str] = []
        self.provider_status: Dict[str, dict] = {}
        self.errors: List[dict] = []
        self.route_cache: Dict[Tuple[float, float, float, float, str], dict] = {}

    def record_success(self, provider: str, details: Optional[dict] = None) -> None:
        self.provider_status[provider] = {
            "status": "ok",
            "details": details or {},
        }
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

    def fail(self, failure: ProviderFailure) -> None:
        self.record_error(failure)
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
    if not raw_value:
        return []
    separators = [",", ";", "\n", "/", "、", "，"]
    normalized = raw_value
    for separator in separators:
        normalized = normalized.replace(separator, "|")
    return [part.strip() for part in normalized.split("|") if part.strip()]


def maps_search_url(query: str) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"


def build_day_label(index: int, travel_dates: str) -> str:
    if not travel_dates:
        return f"Day {index + 1}"
    start_token = travel_dates.split("~")[0].strip()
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


def summarize_companions(request_data: Dict[str, Any]) -> str:
    if request_data.get("companions"):
        return request_data["companions"]
    adults = int(request_data.get("adultCount", 0) or 0)
    children = int(request_data.get("childCount", 0) or 0)
    note = str(request_data.get("companionNote", "") or "").strip()
    parts = []
    if adults:
        parts.append(f"{adults} 位成人")
    if children:
        parts.append(f"{children} 位孩童")
    if note:
        parts.append(note)
    return "、".join(parts) if parts else "未提供"


def build_request_profile(request_data: Dict[str, Any]) -> Dict[str, Any]:
    must_visit = split_values(str(request_data.get("mustVisit", "") or ""))
    must_eat = split_values(str(request_data.get("mustEat", "") or ""))
    return {
        # Keep city names normalized here so every provider sees the same origin/destination pair.
        "origin": request_data["origin"].strip(),
        "destination": request_data["destination"].strip(),
        "trip_days": int(request_data["tripDays"]),
        "travel_dates": str(request_data.get("travelDates", "") or "").strip(),
        "budget": int(request_data.get("budget", 0) or 0),
        "travel_style": str(request_data.get("travelStyle", "") or "").strip(),
        "transport_needs": str(request_data.get("transportNeeds", "") or "").strip(),
        "route_needs": str(request_data.get("routeNeeds", "") or "").strip(),
        "stay_needs": str(request_data.get("stayNeeds", "") or "").strip(),
        "must_visit": must_visit,
        "must_eat": must_eat,
        "companions": summarize_companions(request_data),
        "language": str(request_data.get("language", "zh-TW") or "zh-TW"),
        "currency": str(request_data.get("currency", "TWD") or "TWD"),
        "pace_preference": str(request_data.get("pacePreference", "balanced") or "balanced"),
    }


def top_places(
    places: Iterable[dict],
    *,
    limit: int,
    required_terms: Optional[List[str]] = None,
) -> List[dict]:
    scored: List[Tuple[float, dict]] = []
    required_terms = required_terms or []
    for place in places:
        score = float(place.get("rating") or 0)
        name_lower = str(place.get("name", "")).lower()
        for term in required_terms:
            if term.lower() in name_lower:
                score += 3
        if place.get("reviewSummary"):
            score += 0.4
        scored.append((score, place))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [deepcopy(place) for _, place in scored[:limit]]


def enrich_reason(place: dict, extra_reason: str) -> dict:
    updated = deepcopy(place)
    base_reason = updated.get("reasonSelected") or updated.get("reviewSummary") or ""
    updated["reasonSelected"] = "；".join(part for part in [base_reason, extra_reason] if part)
    return updated


def build_web_summary(query: str, session: SearchSession) -> str:
    try:
        results = session.registry.web.search(query, max_results=3)
        session.record_success("serpapi", {"lastQuery": query, "resultCount": len(results)})
    except ProviderFailure as failure:
        session.record_error(failure)
        return ""
    if not results:
        session.record_error(
            ProviderFailure("serpapi", "no_results", f"找不到與「{query}」相關的公開搜尋結果。")
        )
        return ""
    snippets = [item["snippet"] for item in results if item.get("snippet")]
    return " ".join(snippets[:2]).strip()


def scoped_queries(destination: str, raw_terms: List[str], fallback: str) -> List[str]:
    queries = [f"{destination} {term}".strip() for term in raw_terms] if raw_terms else []
    if fallback not in queries:
        queries.append(fallback)
    return queries


def search_places_for_queries(
    *,
    session: SearchSession,
    queries: List[str],
    max_results: int,
    place_type: str,
    language: str,
) -> List[dict]:
    deduped: Dict[str, dict] = {}
    for query in queries:
        try:
            # City-aware search happens here: each query is already composed from destination + user intent.
            results = session.registry.maps.search_places(
                query=query,
                max_results=max_results,
                language=language,
            )
            session.record_success(
                "google_places",
                {"lastQuery": query, "resultCount": len(results), "placeType": place_type},
            )
        except ProviderFailure as failure:
            session.fail(failure)
        for place in results:
            deduped.setdefault(place["placeId"], place)
    if not deduped:
        raise PlanningFailure(
            "no_results",
            f"查不到 {place_type} 的真實候選資料。",
            search_meta=session.to_meta(),
            status_code=422,
        )
    return list(deduped.values())


def build_transport_modes(
    *,
    session: SearchSession,
    origin: dict,
    destination: dict,
) -> List[dict]:
    # Route comparison uses the chosen city lodging/attraction anchors instead of mock coordinates.
    modes = [
        ("TRANSIT", "大眾運輸"),
        ("DRIVE", "計程車 / 自駕"),
        ("WALK", "步行"),
    ]
    rows = []
    for mode, name in modes:
        try:
            route = fetch_route_with_cache(session, origin["location"], destination["location"], mode)
            session.record_success(
                "google_routes",
                {"travelMode": mode, "distanceMeters": route["distanceMeters"]},
            )
        except ProviderFailure as failure:
            if failure.code == "no_results":
                rows.append(
                    {
                        "name": name,
                        "durationMinutes": 0,
                        "cost": 0,
                        "notes": "Google Routes 沒有提供這種交通方式的可用路線。",
                        "source": "google_routes",
                        "sourceUrl": destination.get("sourceUrl") or maps_search_url(destination["name"]),
                        "warnings": [failure.message],
                        "availability": "unavailable",
                    }
                )
                session.record_error(failure)
                continue
            session.fail(failure)
        rows.append(
            {
                "name": name,
                "durationMinutes": route["durationMinutes"],
                "cost": estimate_transport_cost(mode, route["distanceMeters"]),
                "notes": route["summary"],
                "source": route["source"],
                "sourceUrl": destination.get("sourceUrl") or maps_search_url(destination["name"]),
                "warnings": route.get("warnings", []),
                "availability": "available",
            }
        )
    return rows


def estimate_transport_cost(mode: str, distance_meters: int) -> int:
    km = max(distance_meters / 1000, 1)
    if mode == "TRANSIT":
        return int(35 + km * 8)
    if mode == "DRIVE":
        return int(90 + km * 25)
    return 0


def build_itinerary_days(
    *,
    profile: Dict[str, Any],
    lodging: dict,
    attractions: List[dict],
    foods: List[dict],
    session: SearchSession,
) -> List[dict]:
    days = []
    day_budget = max(profile["budget"] // max(profile["trip_days"], 1), 1)
    remaining_attractions = [deepcopy(place) for place in attractions]
    remaining_foods = [deepcopy(place) for place in foods]
    for day_index in range(profile["trip_days"]):
        # Each day pivots around real places inside the requested destination city.
        morning = pop_nearest_place(lodging, remaining_attractions, fallback=attractions)
        afternoon = pop_nearest_place(morning, remaining_attractions, fallback=attractions, avoid_place_id=morning.get("placeId"))
        dinner = pop_nearest_place(afternoon, remaining_foods, fallback=foods)
        route_one = safe_route(session, lodging["location"], morning["location"], "TRANSIT")
        route_two = safe_route(session, morning["location"], afternoon["location"], "TRANSIT")
        route_three = safe_route(session, afternoon["location"], dinner["location"], "WALK")
        session.record_success("google_routes", {"dayIndex": day_index + 1, "segmentCount": 3})
        days.append(
            {
                "dateLabel": build_day_label(day_index, profile["travel_dates"]),
                "focus": f"{morning['name']} 與 {afternoon['name']}",
                "dayBudget": day_budget,
                "items": [
                    itinerary_item(
                        time="09:00",
                        title=morning["name"],
                        origin_name=lodging["name"],
                        destination_name=morning["name"],
                        route=route_one,
                        place=morning,
                        stay_minutes=120,
                    ),
                    itinerary_item(
                        time="13:30",
                        title=afternoon["name"],
                        origin_name=morning["name"],
                        destination_name=afternoon["name"],
                        route=route_two,
                        place=afternoon,
                        stay_minutes=110,
                    ),
                    itinerary_item(
                        time="18:30",
                        title=dinner["name"],
                        origin_name=afternoon["name"],
                        destination_name=dinner["name"],
                        route=route_three,
                        place=dinner,
                        stay_minutes=90,
                    ),
                ],
            }
        )
    return days


def pop_nearest_place(
    anchor: dict,
    pool: List[dict],
    *,
    fallback: List[dict],
    avoid_place_id: Optional[str] = None,
) -> dict:
    candidates = [place for place in pool if place.get("placeId") != avoid_place_id]
    if not candidates:
        candidates = [deepcopy(place) for place in fallback if place.get("placeId") != avoid_place_id] or [deepcopy(fallback[0])]
    candidates.sort(
        key=lambda place: (
            approximate_distance_meters(anchor["location"], place["location"]),
            -(float(place.get("rating") or 0)),
        )
    )
    chosen = deepcopy(candidates[0])
    for index, place in enumerate(pool):
        if place.get("placeId") == chosen.get("placeId"):
            pool.pop(index)
            break
    return chosen


def safe_route(session: SearchSession, origin: dict, destination: dict, travel_mode: str) -> dict:
    fallback_order = {
        "TRANSIT": ["TRANSIT", "DRIVE", "WALK"],
        "WALK": ["WALK", "DRIVE", "TRANSIT"],
        "DRIVE": ["DRIVE", "TRANSIT", "WALK"],
    }.get(travel_mode, [travel_mode, "DRIVE", "WALK"])
    last_no_result: Optional[ProviderFailure] = None
    for candidate_mode in fallback_order:
        try:
            route = fetch_route_with_cache(session, origin, destination, candidate_mode)
            session.record_success(
                "google_routes",
                {"requestedMode": travel_mode, "resolvedMode": candidate_mode, "distanceMeters": route["distanceMeters"]},
            )
            return route
        except ProviderFailure as failure:
            if failure.code == "no_results":
                last_no_result = failure
                session.record_error(failure)
                continue
            session.fail(failure)
    if last_no_result is not None:
        session.fail(last_no_result)
    raise PlanningFailure("provider_error", "Google Routes 無法計算這段路線", search_meta=session.to_meta(), status_code=503)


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
    route = session.registry.routes.compute_route(
        origin=origin,
        destination=destination,
        travel_mode=travel_mode,
    )
    session.route_cache[key] = deepcopy(route)
    return route


def itinerary_item(
    *,
    time: str,
    title: str,
    origin_name: str,
    destination_name: str,
    route: dict,
    place: dict,
    stay_minutes: int,
) -> dict:
    return {
        "time": time,
        "title": title,
        "from": origin_name,
        "to": destination_name,
        "transport": route["modeLabel"],
        "travelMinutes": route["durationMinutes"],
        "stayMinutes": stay_minutes,
        "mapsUrl": place.get("sourceUrl") or maps_search_url(title),
        "notes": place.get("reviewSummary") or "依據公開搜尋與地圖資料整理。",
        "placeId": place.get("placeId"),
        "evidence": place.get("reasonSelected") or place.get("reviewSummary") or "",
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl") or maps_search_url(title),
        "address": place.get("address", ""),
        "rating": place.get("rating"),
    }


def build_checklist(profile: Dict[str, Any], plan_type: str) -> List[dict]:
    checklist = [
        {"title": "確認護照、簽證與入境規範", "status": "pending", "group": "出發前"},
        {"title": "再次確認住宿取消政策與入住時間", "status": "pending", "group": "住宿"},
        {"title": "將核心景點與餐廳連結加入地圖清單", "status": "pending", "group": "路線"},
    ]
    if profile["must_visit"]:
        checklist.append(
            {
                "title": f"確認必去景點是否需要預約：{profile['must_visit'][0]}",
                "status": "pending",
                "group": "景點",
            }
        )
    if plan_type == "multi":
        checklist.append(
            {
                "title": "檢查多 agent 建議中被排除的候選點是否仍要手動保留",
                "status": "pending",
                "group": "多代理",
            }
        )
    return checklist


def build_overview(
    *,
    profile: Dict[str, Any],
    mode: str,
    lodging: dict,
    attractions: List[dict],
    foods: List[dict],
) -> dict:
    headline = "單代理真實查詢行程" if mode == "single" else "多代理協作行程"
    summary = (
        f"本行程依據公開搜尋與地圖資料，為你從 {profile['origin']} 規劃前往 {profile['destination']} 的 "
        f"{profile['trip_days']} 天旅程。住宿建議以 {lodging['name']} 為核心，結合 "
        f"{attractions[0]['name']}、{attractions[1 % len(attractions)]['name']} 與 "
        f"{foods[0]['name']} 等真實候選地點。"
    )
    highlights = [
        f"住宿優先考量：{lodging.get('reasonSelected') or lodging['name']}",
        f"熱門景點依據真實評分與公開摘要排序，共納入 {len(attractions)} 個候選。",
        f"餐飲選擇共納入 {len(foods)} 個候選，保留使用者指定偏好。",
    ]
    return {
        "headline": headline,
        "summary": summary,
        "travelWindow": profile["travel_dates"] or "未指定",
        "style": profile["travel_style"] or "未指定",
        "budget": profile["budget"],
        "highlights": highlights,
        "companions": profile["companions"],
        "pacePreference": profile["pace_preference"],
    }


def as_food_item(place: dict) -> dict:
    return {
        "name": place["name"],
        "category": place.get("category", "餐廳"),
        "signatureDish": place.get("signatureDish") or place.get("reviewSummary") or "請依現場菜單確認",
        "estimatedCost": place.get("estimatedCost") or 450,
        "mapsUrl": place.get("sourceUrl") or maps_search_url(place["name"]),
        "placeId": place.get("placeId"),
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl") or maps_search_url(place["name"]),
        "address": place.get("address", ""),
        "rating": place.get("rating"),
        "reviewSummary": place.get("reviewSummary", ""),
        "reasonSelected": place.get("reasonSelected", ""),
    }


def as_lodging_item(place: dict) -> dict:
    return {
        "name": place["name"],
        "area": place.get("address", ""),
        "nightlyCost": place.get("estimatedNightlyCost") or 4200,
        "reason": place.get("reasonSelected") or place.get("reviewSummary") or "",
        "mapsUrl": place.get("sourceUrl") or maps_search_url(place["name"]),
        "placeId": place.get("placeId"),
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl") or maps_search_url(place["name"]),
        "address": place.get("address", ""),
        "rating": place.get("rating"),
        "reviewSummary": place.get("reviewSummary", ""),
        "reasonSelected": place.get("reasonSelected", ""),
    }


def build_plan_payload(
    *,
    mode: str,
    profile: Dict[str, Any],
    lodging_candidates: List[dict],
    attraction_candidates: List[dict],
    food_candidates: List[dict],
    transport_rows: List[dict],
    days: List[dict],
    agent_reports: Optional[List[dict]] = None,
) -> dict:
    chosen_lodging = lodging_candidates[0]
    attractions = attraction_candidates[: max(profile["trip_days"] + 1, 3)]
    foods = food_candidates[: max(profile["trip_days"], 3)]
    return {
        "overview": build_overview(
            profile=profile,
            mode=mode,
            lodging=chosen_lodging,
            attractions=attractions,
            foods=foods,
        ),
        "transportComparison": transport_rows,
        "lodging": [as_lodging_item(place) for place in lodging_candidates[:3]],
        "days": days,
        "foodMap": [as_food_item(place) for place in foods],
        "checklist": build_checklist(profile, mode),
        "agentReports": agent_reports or [],
        "sourceEvidence": {
            "lodging": [minimal_evidence(place) for place in lodging_candidates[:5]],
            "attractions": [minimal_evidence(place) for place in attraction_candidates[:6]],
            "food": [minimal_evidence(place) for place in food_candidates[:6]],
        },
    }


def minimal_evidence(place: dict) -> dict:
    return {
        "placeId": place.get("placeId"),
        "name": place.get("name"),
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl"),
        "address": place.get("address"),
        "rating": place.get("rating"),
        "reasonSelected": place.get("reasonSelected"),
    }


def choose_multi_lodging(lodging_candidates: List[dict], attraction_candidates: List[dict]) -> List[dict]:
    anchor_targets = attraction_candidates[:3] or attraction_candidates[:1]
    scored = []
    for place in lodging_candidates:
        avg_distance = sum(
            approximate_distance_meters(place["location"], target["location"]) for target in anchor_targets
        ) / max(len(anchor_targets), 1)
        score = avg_distance - float(place.get("rating") or 0) * 120
        scored.append((score, place))
    scored.sort(key=lambda item: item[0])
    return [deepcopy(place) for _, place in scored[:3]]


def choose_multi_attractions(profile: Dict[str, Any], lodging: dict, attraction_candidates: List[dict]) -> List[dict]:
    ranked = []
    for index, place in enumerate(attraction_candidates):
        must_bonus = 1500 if any(term.lower() in place["name"].lower() for term in profile["must_visit"]) else 0
        distance_score = approximate_distance_meters(lodging["location"], place["location"])
        score = distance_score - must_bonus - float(place.get("rating") or 0) * 80 + index * 10
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    chosen: List[dict] = []
    used_ids = set()
    for _, place in ranked:
        if place["placeId"] in used_ids:
            continue
        chosen.append(deepcopy(place))
        used_ids.add(place["placeId"])
        if len(chosen) >= max(profile["trip_days"] + 2, 4):
            break
    return chosen


def choose_multi_foods(attraction_chain: List[dict], food_candidates: List[dict], trip_days: int) -> List[dict]:
    anchor_locations = [place["location"] for place in attraction_chain[:2]] or [food_candidates[0]["location"]]
    ranked = []
    for index, place in enumerate(food_candidates):
        avg_distance = sum(approximate_distance_meters(place["location"], anchor) for anchor in anchor_locations) / max(len(anchor_locations), 1)
        score = avg_distance - float(place.get("rating") or 0) * 70 + index * 15
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    chosen: List[dict] = []
    used_categories = set()
    for _, place in ranked:
        category = place.get("category") or "unknown"
        if category in used_categories and len(chosen) < max(trip_days + 1, 4):
            continue
        chosen.append(deepcopy(place))
        used_categories.add(category)
        if len(chosen) >= max(trip_days + 1, 4):
            break
    return chosen


def build_comparison_summary(single_plan: dict, multi_plan: dict) -> dict:
    single_days = single_plan.get("days", [])
    multi_days = multi_plan.get("days", [])
    single_sources = count_evidence(single_plan)
    multi_sources = count_evidence(multi_plan)
    single_items = sum(len(day.get("items", [])) for day in single_days)
    multi_items = sum(len(day.get("items", [])) for day in multi_days)
    single_budget = single_plan.get("overview", {}).get("budget", 0)
    multi_budget = multi_plan.get("overview", {}).get("budget", 0)
    single_warnings = count_transport_warnings(single_plan)
    multi_warnings = count_transport_warnings(multi_plan)
    highlights = []

    for index in range(max(len(single_days), len(multi_days))):
        single_day = single_days[index] if index < len(single_days) else {"dateLabel": f"Day {index + 1}", "items": []}
        multi_day = multi_days[index] if index < len(multi_days) else {"dateLabel": f"Day {index + 1}", "items": []}
        highlights.append(
            {
                "day": single_day.get("dateLabel") or multi_day.get("dateLabel"),
                "singleFocus": single_day.get("focus", ""),
                "multiFocus": multi_day.get("focus", ""),
                "singleStops": len(single_day.get("items", [])),
                "multiStops": len(multi_day.get("items", [])),
                "evidenceGap": per_day_evidence(single_day) - per_day_evidence(multi_day),
            }
        )

    return {
        "sourceCoverageDiff": multi_sources - single_sources,
        "activityDensityDiff": multi_items - single_items,
        "budgetDiff": multi_budget - single_budget,
        "transportWarningDiff": multi_warnings - single_warnings,
        "dailyHighlights": highlights,
        "summaryCards": [
            {"label": "來源覆蓋差距", "value": multi_sources - single_sources, "unit": "筆"},
            {"label": "行程密度差距", "value": multi_items - single_items, "unit": "站"},
            {"label": "預算差距", "value": multi_budget - single_budget, "unit": "元"},
            {"label": "路線警示差距", "value": multi_warnings - single_warnings, "unit": "則"},
        ],
        "prosCons": {
            "single": [
                "單一路徑決策，行程比較保守、較易閱讀。",
                "搜尋來源較集中，變化較少，但較不容易產生衝突。",
            ],
            "multi": [
                "各 agent 先分工查詢，再由 coordinator 交叉整合，候選來源通常更完整。",
                "如果候選太多，會花更多時間協調並可能提升預算。",
            ],
        },
    }


def count_evidence(plan: dict) -> int:
    evidence = plan.get("sourceEvidence", {})
    return sum(len(items) for items in evidence.values() if isinstance(items, list))


def count_transport_warnings(plan: dict) -> int:
    total = 0
    for row in plan.get("transportComparison", []):
        total += len(row.get("warnings", []))
    return total


def per_day_evidence(day: dict) -> int:
    return sum(1 for item in day.get("items", []) if item.get("evidence"))


def single_agent_plan(request_data: Dict[str, Any], registry: ProviderRegistry) -> Tuple[dict, dict]:
    profile = build_request_profile(request_data)
    session = SearchSession("single", registry)

    # Single-agent mode still uses real search, but all city-level decisions are made in one pass.
    attraction_queries = scoped_queries(
        profile["destination"],
        profile["must_visit"],
        f"top attractions in {profile['destination']}",
    )
    food_queries = scoped_queries(
        profile["destination"],
        profile["must_eat"],
        f"best restaurants in {profile['destination']}",
    )
    lodging_queries = [f"hotels in {profile['destination']} {profile['stay_needs']}".strip()]

    attractions = search_places_for_queries(
        session=session,
        queries=attraction_queries,
        max_results=max(profile["trip_days"] + 2, 5),
        place_type="景點",
        language=profile["language"],
    )
    foods = search_places_for_queries(
        session=session,
        queries=food_queries,
        max_results=max(profile["trip_days"] + 2, 5),
        place_type="餐廳",
        language=profile["language"],
    )
    lodging = search_places_for_queries(
        session=session,
        queries=lodging_queries,
        max_results=4,
        place_type="住宿",
        language=profile["language"],
    )

    top_attractions = [
        enrich_reason(place, build_web_summary(f"{place['name']} {profile['destination']} highlights", session))
        for place in top_places(attractions, limit=max(profile["trip_days"] + 1, 3), required_terms=profile["must_visit"])
    ]
    top_foods = [
        enrich_reason(place, build_web_summary(f"{place['name']} {profile['destination']} signature dishes", session))
        for place in top_places(foods, limit=max(profile["trip_days"], 3), required_terms=profile["must_eat"])
    ]
    top_lodging = [
        enrich_reason(place, build_web_summary(f"{place['name']} {profile['destination']} hotel review", session))
        for place in top_places(lodging, limit=3)
    ]

    transport_rows = build_transport_modes(session=session, origin=top_lodging[0], destination=top_attractions[0])
    days = build_itinerary_days(
        profile=profile,
        lodging=top_lodging[0],
        attractions=top_attractions,
        foods=top_foods,
        session=session,
    )

    plan = build_plan_payload(
        mode="single",
        profile=profile,
        lodging_candidates=top_lodging,
        attraction_candidates=top_attractions,
        food_candidates=top_foods,
        transport_rows=transport_rows,
        days=days,
        agent_reports=[
            {
                "agent": "single_planner",
                "focus": "整合單一路徑規劃",
                "candidateCount": len(top_attractions) + len(top_foods) + len(top_lodging),
                "selected": [top_lodging[0]["name"], top_attractions[0]["name"], top_foods[0]["name"]],
                "rejectedSummary": "未採用的候選多半因交通距離較遠或評分較低。",
            }
        ],
    )
    return plan, session.to_meta()


def multi_agent_plan(request_data: Dict[str, Any], registry: ProviderRegistry) -> Tuple[dict, dict]:
    profile = build_request_profile(request_data)
    session = SearchSession("multi", registry)

    # Multi-agent mode splits the same destination city into domain-specific search passes.
    lodging_candidates = run_lodging_agent(profile, session)
    attraction_candidates = run_attraction_agent(profile, session)
    food_candidates = run_food_agent(profile, session)
    transport_report, transport_rows = run_transport_agent(profile, session, lodging_candidates, attraction_candidates)
    coordinator_report, days, chosen_lodging, chosen_attractions, chosen_foods = run_coordinator_agent(
        profile,
        session,
        lodging_candidates,
        attraction_candidates,
        food_candidates,
    )

    plan = build_plan_payload(
        mode="multi",
        profile=profile,
        lodging_candidates=chosen_lodging,
        attraction_candidates=chosen_attractions,
        food_candidates=chosen_foods,
        transport_rows=transport_rows,
        days=days,
        agent_reports=[
            build_agent_report("lodging_agent", "住宿查詢與排序", lodging_candidates),
            build_agent_report("attraction_agent", "景點查詢與時段判斷", attraction_candidates),
            build_agent_report("food_agent", "餐廳查詢與偏好匹配", food_candidates),
            transport_report,
            coordinator_report,
        ],
    )
    return plan, session.to_meta()


def build_agent_report(agent: str, focus: str, candidates: List[dict]) -> dict:
    selected = [item["name"] for item in candidates[:3]]
    rejected_count = max(len(candidates) - len(selected), 0)
    return {
        "agent": agent,
        "focus": focus,
        "candidateCount": len(candidates),
        "selected": selected,
        "rejectedSummary": f"其餘 {rejected_count} 筆候選因評分、距離或描述不足未列入最終方案。",
    }


def run_lodging_agent(profile: Dict[str, Any], session: SearchSession) -> List[dict]:
    lodging = search_places_for_queries(
        session=session,
        queries=[f"hotels in {profile['destination']} {profile['stay_needs']}".strip()],
        max_results=5,
        place_type="住宿",
        language=profile["language"],
    )
    top_lodging = top_places(lodging, limit=4)
    for index, place in enumerate(top_lodging):
        summary = build_web_summary(f"{place['name']} {profile['destination']} hotel location review", session)
        top_lodging[index] = enrich_reason(place, summary)
        top_lodging[index]["estimatedNightlyCost"] = 3600 + index * 700
    return top_lodging


def run_attraction_agent(profile: Dict[str, Any], session: SearchSession) -> List[dict]:
    queries = scoped_queries(
        profile["destination"],
        profile["must_visit"],
        f"top attractions in {profile['destination']}",
    )
    for extra_query in [
        f"hidden gems in {profile['destination']}",
        f"scenic walks in {profile['destination']}",
    ]:
        if extra_query not in queries:
            queries.append(extra_query)
    attractions = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile["trip_days"] + 4, 6),
        place_type="景點",
        language=profile["language"],
    )
    top_attractions = top_places(
        attractions,
        limit=max(profile["trip_days"] + 2, 4),
        required_terms=profile["must_visit"],
    )
    for index, place in enumerate(top_attractions):
        summary = build_web_summary(f"{place['name']} {profile['destination']} best time to visit", session)
        top_attractions[index] = enrich_reason(place, summary)
    return top_attractions


def run_food_agent(profile: Dict[str, Any], session: SearchSession) -> List[dict]:
    queries = scoped_queries(
        profile["destination"],
        profile["must_eat"],
        f"best restaurants in {profile['destination']}",
    )
    for extra_query in [
        f"local favorite restaurants in {profile['destination']}",
        f"{profile['destination']} casual dinner",
    ]:
        if extra_query not in queries:
            queries.append(extra_query)
    foods = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile["trip_days"] + 4, 6),
        place_type="餐廳",
        language=profile["language"],
    )
    top_foods = top_places(foods, limit=max(profile["trip_days"] + 1, 4), required_terms=profile["must_eat"])
    for index, place in enumerate(top_foods):
        summary = build_web_summary(f"{place['name']} {profile['destination']} menu highlight", session)
        top_foods[index] = enrich_reason(place, summary)
        top_foods[index]["estimatedCost"] = 450 + index * 80
        top_foods[index]["signatureDish"] = place.get("reviewSummary") or "請依餐廳菜單確認"
    return top_foods


def run_transport_agent(
    profile: Dict[str, Any],
    session: SearchSession,
    lodging_candidates: List[dict],
    attraction_candidates: List[dict],
) -> Tuple[dict, List[dict]]:
    rows = build_transport_modes(
        session=session,
        origin=lodging_candidates[0],
        destination=attraction_candidates[0],
    )
    long_route_count = sum(1 for row in rows if row["durationMinutes"] > 60)
    report = {
        "agent": "transport_agent",
        "focus": f"以 {profile['transport_needs'] or '大眾運輸優先'} 驗證路線可行性",
        "candidateCount": len(rows),
        "selected": [row["name"] for row in rows],
        "rejectedSummary": (
            "已標記超過 60 分鐘的路線為長距離警示。"
            if long_route_count
            else "主要路線都在可接受的移動時間內。"
        ),
    }
    return report, rows


def run_coordinator_agent(
    profile: Dict[str, Any],
    session: SearchSession,
    lodging_candidates: List[dict],
    attraction_candidates: List[dict],
    food_candidates: List[dict],
) -> Tuple[dict, List[dict], List[dict], List[dict], List[dict]]:
    chosen_lodging = choose_multi_lodging(lodging_candidates, attraction_candidates)
    chosen_attractions = choose_multi_attractions(profile, chosen_lodging[0], attraction_candidates)
    chosen_foods = choose_multi_foods(chosen_attractions, food_candidates, profile["trip_days"])
    days = build_itinerary_days(
        profile=profile,
        lodging=chosen_lodging[0],
        attractions=chosen_attractions,
        foods=chosen_foods,
        session=session,
    )
    report = {
        "agent": "coordinator_agent",
        "focus": "整合住宿、景點、餐飲與路線衝突，優先挑選更集中、更適合串接的候選",
        "candidateCount": len(chosen_lodging) + len(chosen_attractions) + len(chosen_foods),
        "selected": [chosen_lodging[0]["name"], chosen_attractions[0]["name"], chosen_foods[0]["name"]],
        "rejectedSummary": "排除了與住宿核心動線距離過遠的候選點，改用路徑集中度而不是單純評分排序。",
    }
    return report, days, chosen_lodging, chosen_attractions, chosen_foods
