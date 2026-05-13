from __future__ import annotations

"""Search, deduplication, and ranking helpers for trip candidates."""

from copy import deepcopy
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from search_providers import ProviderFailure

from .planning_models import (
    BudgetPlan,
    Place,
    PlanningFailure,
    PlanningProfile,
    SearchSession,
    StrategyGuidance,
    build_place_fingerprint,
)


def top_places(
    places: Iterable[Place],
    *,
    limit: int,
    required_terms: Optional[List[str]] = None,
    exclude_terms: Optional[List[str]] = None,
) -> List[Place]:
    required_terms = required_terms or []
    exclude_terms = [term.lower() for term in (exclude_terms or [])]
    scored: List[Tuple[float, Place]] = []
    for place in places:
        lower_name = str(place.get("name", "")).lower()
        if any(term and term in lower_name for term in exclude_terms):
            continue
        score = float(place.get("rating") or 0)
        if place.get("reviewSummary"):
            score += 0.4
        for term in required_terms:
            if term.lower() in lower_name:
                score += 3.0
        scored.append((score, place))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [deepcopy(place) for _, place in scored[:limit]]


def enrich_reason(place: Place, extra_reason: str) -> Place:
    updated = deepcopy(place)
    reasons = [updated.get("reasonSelected") or updated.get("reviewSummary") or ""]
    if extra_reason:
        reasons.append(extra_reason)
    updated["reasonSelected"] = " ".join(part for part in reasons if part)
    return updated


def build_web_summary(query: str, session: SearchSession) -> str:
    try:
        results = session.registry.web.search(query, max_results=3)
        session.record_success("serpapi", {"lastQuery": query, "resultCount": len(results)})
    except ProviderFailure as failure:
        session.record_error(failure)
        return ""
    snippets = [item.get("snippet", "").strip() for item in results if item.get("snippet")]
    return " ".join(snippets[:2]).strip()


def scoped_queries(destination: str, raw_terms: List[str], fallback: str, strategy_terms: Optional[List[str]] = None) -> List[str]:
    queries = [f"{destination} {term}".strip() for term in raw_terms]
    for term in strategy_terms or []:
        query = f"{destination} {term}".strip()
        if query not in queries:
            queries.append(query)
    if fallback not in queries:
        queries.append(fallback)
    return queries


def dedupe_places(places: Sequence[Place]) -> List[Place]:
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
        value for value in deduped_by_fingerprint.values() if value.get("placeId") not in deduped_by_id
    ]


def search_places_for_queries(
    *,
    session: SearchSession,
    queries: List[str],
    max_results: int,
    place_type: str,
    language: str,
) -> List[Place]:
    collected: List[Place] = []
    last_no_result: ProviderFailure | None = None
    for query in queries:
        try:
            results = session.registry.maps.search_places(query=query, max_results=max_results, language=language)
            session.record_success(
                "google_places",
                {"lastQuery": query, "resultCount": len(results), "placeType": place_type},
            )
        except ProviderFailure as failure:
            if failure.code == "no_results":
                session.record_error(failure)
                last_no_result = failure
                continue
            session.fail(failure)
        collected.extend(results)
    deduped = dedupe_places(collected)
    if not deduped:
        if last_no_result is not None:
            raise PlanningFailure(
                "no_results",
                last_no_result.message,
                search_meta=session.to_meta(),
                status_code=422,
            )
        raise PlanningFailure(
            "no_results",
            f"No {place_type} candidates were found.",
            search_meta=session.to_meta(),
            status_code=422,
        )
    return deduped


def choose_multi_lodging(
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    budget_plan: Optional[BudgetPlan] = None,
    lodging_area_hint: str = "",
    route_time_lookup: Optional[Dict[tuple, int]] = None,
) -> List[Place]:
    anchor_targets = attraction_candidates[: min(3, len(attraction_candidates))]
    ranked: List[Tuple[float, Place]] = []
    for place in lodging_candidates:
        if not anchor_targets:
            ranked.append((0.0, place))
            continue
        route_minutes = [
            int(route_time_lookup.get((place.get("placeId"), target.get("placeId")), 9999))
            for target in anchor_targets
        ] if route_time_lookup else [9999 for _ in anchor_targets]
        avg_route_minutes = sum(route_minutes) / len(route_minutes)
        budget_penalty = 0.0
        nightly_cost = float(place.get("estimatedNightlyCost") or 0)
        if budget_plan and budget_plan.lodging_budget:
            nightly_cap = budget_plan.lodging_budget / max(len(anchor_targets), 1)
            budget_penalty = max(nightly_cost - nightly_cap, 0) * 0.2
        hint_bonus = -300 if lodging_area_hint and lodging_area_hint.lower() in str(place.get("address", "")).lower() else 0
        score = avg_route_minutes * 30 + budget_penalty + hint_bonus - float(place.get("rating") or 0) * 120
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    return [deepcopy(place) for _, place in ranked[:3]]


def choose_multi_attractions(
    profile: PlanningProfile,
    lodging: Place,
    attraction_candidates: List[Place],
    travel_time_lookup: Optional[Dict[tuple, int]] = None,
    budget_plan: Optional[BudgetPlan] = None,
) -> List[Place]:
    ranked: List[Tuple[float, Place]] = []
    attraction_budget_cap = 0
    if budget_plan:
        attraction_budget_cap = budget_plan.attraction_budget // max(profile.trip_days * 2, 1)
    for index, place in enumerate(attraction_candidates):
        must_bonus = 1500 if any(term.lower() in place["name"].lower() for term in profile.must_visit) else 0
        travel_minutes = int(travel_time_lookup.get((lodging.get("placeId"), place.get("placeId")), 9999)) if travel_time_lookup else 9999
        budget_penalty = 0
        estimated_cost = int(place.get("estimatedCost") or 250)
        if attraction_budget_cap:
            budget_penalty = max(estimated_cost - attraction_budget_cap, 0) * 4
        score = (
            travel_minutes * 40
            + budget_penalty
            - must_bonus
            - float(place.get("rating") or 0) * 80
            + index * 10
        )
        ranked.append((score, place))
    ranked.sort(key=lambda item: item[0])
    chosen: List[Place] = []
    used_ids = set()
    for _, place in ranked:
        place_id = place.get("placeId")
        if place_id in used_ids:
            continue
        chosen.append(deepcopy(place))
        used_ids.add(place_id)
        if len(chosen) >= max(profile.trip_days * 2, 4):
            break
    return chosen


def choose_multi_foods(
    attraction_chain: List[Place],
    food_candidates: List[Place],
    trip_days: int,
    budget_plan: Optional[BudgetPlan] = None,
    travel_time_lookup: Optional[Dict[tuple, int]] = None,
) -> List[Place]:
    anchor_places = attraction_chain[: min(3, len(attraction_chain))]
    per_meal_cap = 0
    if budget_plan:
        per_meal_cap = budget_plan.food_budget // max(trip_days, 1)
    ranked: List[Tuple[float, Place]] = []
    for index, place in enumerate(food_candidates):
        avg_route_minutes = 9999.0
        if anchor_places:
            values = [
                int(travel_time_lookup.get((anchor.get("placeId"), place.get("placeId")), 9999))
                for anchor in anchor_places
            ] if travel_time_lookup else [9999 for _ in anchor_places]
            avg_route_minutes = sum(values) / len(values)
        cost = int(place.get("estimatedCost") or 450)
        budget_penalty = max(cost - per_meal_cap, 0) * 5 if per_meal_cap else 0
        score = avg_route_minutes * 25 + budget_penalty - float(place.get("rating") or 0) * 70 + index * 15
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


def build_default_strategy(profile: PlanningProfile) -> StrategyGuidance:
    return StrategyGuidance(
        search_topics=[
            f"{profile.destination} transit-friendly neighborhoods",
            f"{profile.destination} highlights matching {profile.travel_style or 'balanced travel'}",
            f"{profile.destination} food picks within budget",
        ],
        exclude_terms=["luxury"] if profile.budget and profile.budget < 12000 else [],
        transport_strategy=profile.transport_needs or "Prefer public transit unless routes are too long.",
        lodging_area_hint=profile.destination,
        budget_focus="Reserve budget for intercity transport and lodging before daily activities.",
        search_keywords={
            "lodging": [f"hotels in {profile.destination} near transit"],
            "attractions": profile.must_visit or [f"top attractions in {profile.destination}"],
            "food": profile.must_eat or [f"best restaurants in {profile.destination}"],
            "transport": [f"{profile.origin} to {profile.destination} train", f"{profile.destination} transit pass"],
        },
        reasoning="Fallback strategy based on the destination, explicit preferences, and budget-aware defaults.",
        used_llm=False,
        fallback_triggered=True,
    )
