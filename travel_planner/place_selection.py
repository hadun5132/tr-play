from __future__ import annotations  # 允許前向型別提示

"""Search, deduplication, and ranking helpers for trip candidates."""  # 地點搜尋、去重、排序邏輯

from copy import deepcopy
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from search_providers import ProviderFailure

from .planning_models import (
    Place,
    PlanningFailure,
    PlanningProfile,
    SearchSession,
    approximate_distance_meters,
    build_place_fingerprint,
)


def top_places(
    places: Iterable[Place],
    *,
    limit: int,
    required_terms: Optional[List[str]] = None,
) -> List[Place]:
    # Blend rating and request-term matches so explicit user preferences can outrank raw scores.
    required_terms = required_terms or []
    scored: List[Tuple[float, Place]] = []  # 暫存每個候選的分數
    for place in places:
        score = float(place.get("rating") or 0)  # 先以評分當基礎分
        lower_name = str(place.get("name", "")).lower()  # 之後用來比對必去/必吃關鍵字
        if place.get("reviewSummary"):
            score += 0.4
        for term in required_terms:
            if term.lower() in lower_name:
                score += 3.0
        scored.append((score, place))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [deepcopy(place) for _, place in scored[:limit]]


def enrich_reason(place: Place, extra_reason: str) -> Place:
    updated = deepcopy(place)  # 不直接改原物件，避免副作用
    reasons = [updated.get("reasonSelected") or updated.get("reviewSummary") or ""]  # 先保留原本理由
    if extra_reason:
        reasons.append(extra_reason)
    updated["reasonSelected"] = " ".join(part for part in reasons if part)
    return updated


def build_web_summary(query: str, session: SearchSession) -> str:
    # Web summaries add human-readable evidence without blocking the whole plan on one failure.
    try:
        results = session.registry.web.search(query, max_results=3)
        session.record_success("serpapi", {"lastQuery": query, "resultCount": len(results)})
    except ProviderFailure as failure:
        session.record_error(failure)
        return ""
    snippets = [item.get("snippet", "").strip() for item in results if item.get("snippet")]
    return " ".join(snippets[:2]).strip()


def scoped_queries(destination: str, raw_terms: List[str], fallback: str) -> List[str]:
    queries = [f"{destination} {term}".strip() for term in raw_terms]  # 把城市名加到每個使用者關鍵字前面
    if fallback not in queries:
        queries.append(fallback)
    return queries


def dedupe_places(places: Sequence[Place]) -> List[Place]:
    # Deduplicate by provider id first, then by normalized name/location as a fallback.
    deduped_by_id: Dict[str, Place] = {}
    deduped_by_fingerprint: Dict[tuple, Place] = {}
    for place in places:
        place_id = str(place.get("placeId") or "")
        if place_id and place_id not in deduped_by_id:
            deduped_by_id[place_id] = deepcopy(place)
            continue
        fingerprint = build_place_fingerprint(place)
        key = (fingerprint.normalized_name, fingerprint.rounded_latitude, fingerprint.rounded_longitude)
        if key not in deduped_by_fingerprint:
            deduped_by_fingerprint[key] = deepcopy(place)
    return list(deduped_by_id.values()) + [
        value for key, value in deduped_by_fingerprint.items() if value.get("placeId") not in deduped_by_id
    ]


def search_places_for_queries(
    *,
    session: SearchSession,
    queries: List[str],
    max_results: int,
    place_type: str,
    language: str,
) -> List[Place]:
    # Search multiple query variants, then collapse them into one candidate pool.
    collected: List[Place] = []  # 收集每一組 query 找到的所有地點
    for query in queries:
        try:
            results = session.registry.maps.search_places(query=query, max_results=max_results, language=language)
            session.record_success(
                "google_places",
                {"lastQuery": query, "resultCount": len(results), "placeType": place_type},
            )
        except ProviderFailure as failure:
            session.fail(failure)
        collected.extend(results)  # 多組 query 的結果先合併
    deduped = dedupe_places(collected)  # 再去除重複地點
    if not deduped:
        raise PlanningFailure(
            "no_results",
            f"找不到符合條件的{place_type}候選。",
            search_meta=session.to_meta(),
            status_code=422,
        )
    return deduped


def choose_multi_lodging(lodging_candidates: List[Place], attraction_candidates: List[Place]) -> List[Place]:
    # Prefer hotels that stay close to the early attraction anchors instead of pure rating order.
    anchor_targets = attraction_candidates[: min(3, len(attraction_candidates))]
    ranked: List[Tuple[float, Place]] = []  # 分數越低代表越適合當基地
    for place in lodging_candidates:
        if not anchor_targets:
            ranked.append((0.0, place))
            continue
        avg_distance = sum(
            approximate_distance_meters(place["location"], target["location"]) for target in anchor_targets
        ) / len(anchor_targets)
        score = avg_distance - float(place.get("rating") or 0) * 120
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    return [deepcopy(place) for _, place in ranked[:3]]


def choose_multi_attractions(profile: PlanningProfile, lodging: Place, attraction_candidates: List[Place]) -> List[Place]:
    # Balance must-visit intent, lodging distance, and rating when selecting the attraction chain.
    ranked: List[Tuple[float, Place]] = []  # 綜合距離、評分、必去條件來打分
    for index, place in enumerate(attraction_candidates):
        must_bonus = 1500 if any(term.lower() in place["name"].lower() for term in profile.must_visit) else 0
        distance_score = approximate_distance_meters(lodging["location"], place["location"])
        score = distance_score - must_bonus - float(place.get("rating") or 0) * 80 + index * 10
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    chosen: List[Place] = []  # 最終保留的景點鏈
    used_ids = set()  # 避免重複選到相同 placeId
    for _, place in ranked:
        place_id = place.get("placeId")
        if place_id in used_ids:
            continue
        chosen.append(deepcopy(place))
        used_ids.add(place_id)
        if len(chosen) >= max(profile.trip_days * 2, 4):
            break
    return chosen


def choose_multi_foods(attraction_chain: List[Place], food_candidates: List[Place], trip_days: int) -> List[Place]:
    # Spread meal choices across categories so the final plan is not too repetitive.
    anchor_locations = [place["location"] for place in attraction_chain[: min(3, len(attraction_chain))]]
    ranked: List[Tuple[float, Place]] = []  # 綜合距離、評分與多樣性需求來打分
    for index, place in enumerate(food_candidates):
        avg_distance = 0.0
        if anchor_locations:
            avg_distance = sum(
                approximate_distance_meters(place["location"], anchor) for anchor in anchor_locations
            ) / len(anchor_locations)
        score = avg_distance - float(place.get("rating") or 0) * 70 + index * 15
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    chosen: List[Place] = []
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
