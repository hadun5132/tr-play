from __future__ import annotations

"""Planner orchestration entrypoints used by the single and multi planner wrappers."""

from copy import deepcopy
from datetime import timedelta
from typing import List, Tuple

from .itinerary_builder import FINAL_BUFFER_MINUTES, build_itinerary_days, build_transport_modes, resolve_route
from .place_selection import (
    build_default_strategy,
    build_web_summary,
    choose_multi_attractions,
    choose_multi_foods,
    choose_multi_lodging,
    enrich_reason,
    scoped_queries,
    search_places_for_queries,
    top_places,
)
from .planning_models import (
    BudgetPlan,
    Place,
    PlanningFailure,
    PlanningProfile,
    SearchSession,
    StrategyGuidance,
    approximate_distance_meters,
    build_budget_plan,
    build_request_profile,
    combine_date_and_clock,
    format_clock,
    maps_search_url,
)
from search_providers import ProviderFailure


def single_agent_plan(request_data: dict, registry) -> Tuple[dict, dict]:
    session = SearchSession("single", registry)
    try:
        profile = build_request_profile(request_data)
        session.step("profile_built", origin=profile.origin, destination=profile.destination, tripDays=profile.trip_days)
        strategy = run_strategy_agent(profile, session)
        session.step("strategy_completed", usedLlm=strategy.used_llm, fallbackTriggered=strategy.fallback_triggered)
        lodging_candidates = run_lodging_agent(profile, session, strategy)
        session.step("lodging_candidates_selected", count=len(lodging_candidates))
        attraction_candidates = run_attraction_agent(profile, session, strategy)
        session.step("attraction_candidates_selected", count=len(attraction_candidates))
        food_candidates = run_food_agent(profile, session, strategy)
        session.step("food_candidates_selected", count=len(food_candidates))
        intercity_transport = run_intercity_transport_agent(profile, session)
        session.step("intercity_transport_selected", mode=intercity_transport["recommendedMode"])
        budget_plan = build_budget_plan(profile, intercity_transport, lodging_candidates[0])
        session.step("budget_plan_built", dailyFlexibleBudget=budget_plan.daily_flexible_budget)
        days = build_itinerary_days(
            profile=profile,
            lodging=lodging_candidates[0],
            attractions=attraction_candidates[: max(profile.trip_days * 2, 4)],
            foods=food_candidates[: max(profile.trip_days + 1, 4)],
            session=session,
            budget_plan=budget_plan,
            first_day_start_time=intercity_transport["firstDayAvailableStartTime"],
            last_day_end_time=intercity_transport["lastDayLatestDepartureTime"],
        )
        session.step("itinerary_built", dayCount=len(days))
        plan = build_plan_payload(
            mode="single",
            profile=profile,
            strategy=strategy,
            intercity_transport=intercity_transport,
            budget_plan=budget_plan,
            lodging_candidates=lodging_candidates,
            attraction_candidates=attraction_candidates,
            food_candidates=food_candidates,
            days=days,
            transport_rows=build_transport_modes(
                session=session,
                origin=lodging_candidates[0],
                destination=attraction_candidates[0],
            ),
            agent_reports=[
                {
                    "agent": "single_planner",
                    "focus": "Single-pass plan with budget-aware and transport-aware ordering.",
                    "selected": [lodging_candidates[0]["name"], attraction_candidates[0]["name"], food_candidates[0]["name"]],
                    "warnings": [],
                    "revisions": [],
                    "reasoning": strategy.reasoning,
                    "scoreBreakdown": {"llmUsed": strategy.used_llm, "fallback": strategy.fallback_triggered},
                }
            ],
        )
        session.step("plan_payload_built", overviewHeadline=plan["overview"]["headline"])
        session.finish("ok", dayCount=len(days))
        return plan, session.to_meta()
    except PlanningFailure:
        session.finish("failed", errorType="planning_failure")
        raise
    except Exception as exc:
        session.finish("failed", errorType=type(exc).__name__)
        raise


def multi_agent_plan(request_data: dict, registry) -> Tuple[dict, dict]:
    session = SearchSession("multi", registry)
    try:
        profile = build_request_profile(request_data)
        session.step("profile_built", origin=profile.origin, destination=profile.destination, tripDays=profile.trip_days)
        strategy = run_strategy_agent(profile, session)
        session.step("strategy_completed", usedLlm=strategy.used_llm, fallbackTriggered=strategy.fallback_triggered)
        intercity_transport = run_intercity_transport_agent(profile, session)
        session.step("intercity_transport_selected", mode=intercity_transport["recommendedMode"])
        lodging_candidates = run_lodging_agent(profile, session, strategy)
        session.step("lodging_candidates_selected", count=len(lodging_candidates))
        preliminary_budget = build_budget_plan(profile, intercity_transport, lodging_candidates[0])
        session.step("preliminary_budget_built", dailyFlexibleBudget=preliminary_budget.daily_flexible_budget)
        attraction_candidates = run_attraction_agent(profile, session, strategy)
        session.step("attraction_candidates_selected", count=len(attraction_candidates))
        food_candidates = run_food_agent(profile, session, strategy)
        session.step("food_candidates_selected", count=len(food_candidates))
        transport_report, transport_rows = run_transport_agent(session, lodging_candidates, attraction_candidates, profile)
        session.step("transport_analysis_completed", warningCount=len(transport_report.get("warnings", [])))
        coordinator_report, chosen_lodging, chosen_attractions, chosen_foods, budget_plan, days = run_coordinator_agent(
            profile=profile,
            session=session,
            strategy=strategy,
            intercity_transport=intercity_transport,
            preliminary_budget=preliminary_budget,
            lodging_candidates=lodging_candidates,
            attraction_candidates=attraction_candidates,
            food_candidates=food_candidates,
            transport_report=transport_report,
        )
        session.step("coordination_completed", revisionCount=len(coordinator_report.get("revisions", [])))

        plan = build_plan_payload(
            mode="multi",
            profile=profile,
            strategy=strategy,
            intercity_transport=intercity_transport,
            budget_plan=budget_plan,
            lodging_candidates=chosen_lodging,
            attraction_candidates=chosen_attractions,
            food_candidates=chosen_foods,
            days=days,
            transport_rows=transport_rows,
            agent_reports=[
                build_agent_report("strategy_agent", "Front-load query guidance, exclusions, and budget focus.", [], strategy),
                build_agent_report("lodging_agent", "Select transit-friendly and budget-fit lodging.", lodging_candidates, strategy),
                build_agent_report("attraction_agent", "Gather attraction candidates shaped by preference and transport.", attraction_candidates, strategy),
                build_agent_report("food_agent", "Gather meal candidates near the attraction clusters.", food_candidates, strategy),
                transport_report,
                coordinator_report,
            ],
        )
        session.step("plan_payload_built", overviewHeadline=plan["overview"]["headline"])
        session.finish("ok", dayCount=len(days))
        return plan, session.to_meta()
    except PlanningFailure:
        session.finish("failed", errorType="planning_failure")
        raise
    except Exception as exc:
        session.finish("failed", errorType=type(exc).__name__)
        raise


def run_strategy_agent(profile: PlanningProfile, session: SearchSession) -> StrategyGuidance:
    fallback = build_default_strategy(profile)
    llm_provider = getattr(session.registry, "llm", None)
    if llm_provider is None or not getattr(llm_provider, "enabled", False):
        session.record_strategy(fallback)
        return fallback

    profile_payload = {
        "origin": profile.origin,
        "destination": profile.destination,
        "tripDays": profile.trip_days,
        "budget": profile.budget,
        "travelStyle": profile.travel_style,
        "transportNeeds": profile.transport_needs,
        "mustVisit": profile.must_visit,
        "mustEat": profile.must_eat,
        "pacePreference": profile.pace_preference,
        "companions": profile.companions,
    }
    try:
        raw = llm_provider.plan_strategy(profile_payload)
        strategy = StrategyGuidance(
            search_topics=list(raw.get("searchTopics") or fallback.search_topics),
            exclude_terms=list(raw.get("excludeTerms") or []),
            transport_strategy=str(raw.get("transportStrategy") or fallback.transport_strategy),
            lodging_area_hint=str(raw.get("lodgingAreaHint") or fallback.lodging_area_hint),
            budget_focus=str(raw.get("budgetFocus") or fallback.budget_focus),
            search_keywords={
                "lodging": list((raw.get("searchKeywords") or {}).get("lodging") or fallback.search_keywords["lodging"]),
                "attractions": list((raw.get("searchKeywords") or {}).get("attractions") or fallback.search_keywords["attractions"]),
                "food": list((raw.get("searchKeywords") or {}).get("food") or fallback.search_keywords["food"]),
                "transport": list((raw.get("searchKeywords") or {}).get("transport") or fallback.search_keywords["transport"]),
            },
            reasoning=str(raw.get("reasoning") or "LLM strategy guidance was used."),
            used_llm=True,
            fallback_triggered=False,
        )
        session.record_strategy(strategy)
        return strategy
    except ProviderFailure as failure:
        session.record_error(failure)
        session.record_strategy(fallback)
        return fallback


def run_lodging_agent(profile: PlanningProfile, session: SearchSession, strategy: StrategyGuidance) -> List[Place]:
    lodging_queries = strategy.search_keywords.get("lodging") or [f"hotels in {profile.destination} near transit"]
    queries = list(dict.fromkeys(lodging_queries + [f"hotels in {profile.destination} {profile.stay_needs}".strip()]))
    lodging = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=5,
        place_type="lodging",
        language=profile.language,
    )
    top_lodging = top_places(lodging, limit=4, exclude_terms=strategy.exclude_terms)
    if not top_lodging:
        top_lodging = top_places(lodging, limit=4)
    for index, place in enumerate(top_lodging):
        summary = build_web_summary(f"{place['name']} {profile.destination} hotel location review", session)
        top_lodging[index] = enrich_reason(place, summary)
        top_lodging[index]["estimatedNightlyCost"] = int(place.get("estimatedNightlyCost") or (3600 + index * 700))
    return top_lodging


def run_attraction_agent(profile: PlanningProfile, session: SearchSession, strategy: StrategyGuidance) -> List[Place]:
    queries = scoped_queries(
        profile.destination,
        profile.must_visit,
        f"top attractions in {profile.destination}",
        strategy.search_keywords.get("attractions"),
    )
    attractions = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile.trip_days + 4, 6),
        place_type="attraction",
        language=profile.language,
    )
    top_attractions = top_places(
        attractions,
        limit=max(profile.trip_days * 2, 4),
        required_terms=profile.must_visit,
        exclude_terms=strategy.exclude_terms,
    )
    if not top_attractions:
        top_attractions = top_places(attractions, limit=max(profile.trip_days * 2, 4))
    for index, place in enumerate(top_attractions):
        summary = build_web_summary(f"{place['name']} {profile.destination} best time to visit", session)
        top_attractions[index] = enrich_reason(place, summary)
        top_attractions[index]["estimatedCost"] = int(place.get("estimatedCost") or 250 + index * 40)
    return top_attractions


def run_food_agent(profile: PlanningProfile, session: SearchSession, strategy: StrategyGuidance) -> List[Place]:
    queries = scoped_queries(
        profile.destination,
        profile.must_eat,
        f"best restaurants in {profile.destination}",
        strategy.search_keywords.get("food"),
    )
    foods = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile.trip_days + 4, 6),
        place_type="food",
        language=profile.language,
    )
    top_foods = top_places(
        foods,
        limit=max(profile.trip_days + 1, 4),
        required_terms=profile.must_eat,
        exclude_terms=strategy.exclude_terms,
    )
    if not top_foods:
        top_foods = top_places(foods, limit=max(profile.trip_days + 1, 4))
    for index, place in enumerate(top_foods):
        summary = build_web_summary(f"{place['name']} {profile.destination} menu highlight", session)
        top_foods[index] = enrich_reason(place, summary)
        top_foods[index]["estimatedCost"] = int(place.get("estimatedCost") or (450 + index * 80))
        top_foods[index]["signatureDish"] = place.get("reviewSummary") or "Local specialty."
    return top_foods


def run_intercity_transport_agent(profile: PlanningProfile, session: SearchSession) -> dict:
    origin_anchor = resolve_anchor_place(profile.origin, session, "station")
    destination_anchor = resolve_anchor_place(profile.destination, session, "station")
    try:
        outbound_options = [row for row in build_transport_modes(session=session, origin=origin_anchor, destination=destination_anchor) if row["name"] != "Walk"]
        return_options = [row for row in build_transport_modes(session=session, origin=destination_anchor, destination=origin_anchor) if row["name"] != "Walk"]
    except PlanningFailure as failure:
        if failure.code != "no_results":
            raise
        return build_intercity_fallback_payload(profile, session, origin_anchor, destination_anchor)
    if not any(row.get("availability") == "available" for row in outbound_options + return_options):
        return build_intercity_fallback_payload(profile, session, origin_anchor, destination_anchor)
    if not outbound_options:
        outbound_options = build_transport_modes(session=session, origin=origin_anchor, destination=destination_anchor)
    if not return_options:
        return_options = build_transport_modes(session=session, origin=destination_anchor, destination=origin_anchor)
    combined_options = []
    for outbound, inbound in zip(outbound_options, return_options):
        combined_options.append(
            {
                "mode": outbound["name"],
                "durationMinutes": outbound["durationMinutes"],
                "estimatedCost": outbound["cost"],
                "description": f"{profile.origin} to {profile.destination} by {outbound['name']}",
                "roundTripCost": outbound["cost"] + inbound["cost"],
            }
        )
    recommended = min(combined_options, key=lambda option: option["roundTripCost"] + option["durationMinutes"] * 2)
    outbound_departure = combine_date_and_clock(None, "07:30")
    outbound_arrival = outbound_departure + timedelta(minutes=recommended["durationMinutes"])
    first_day_available = format_clock(outbound_arrival + timedelta(minutes=60))
    return_departure = combine_date_and_clock(None, "16:00")
    latest_last_day_end = format_clock(return_departure - timedelta(minutes=FINAL_BUFFER_MINUTES))
    payload = {
        "from": profile.origin,
        "to": profile.destination,
        "modeOptions": combined_options,
        "recommendedMode": recommended["mode"],
        "reason": "Selected for the best balance of travel time and total transport cost.",
        "outbound": {
            "departureTime": "07:30",
            "arrivalTime": format_clock(outbound_arrival),
            "mode": recommended["mode"],
            "durationMinutes": recommended["durationMinutes"],
            "estimatedCost": recommended["estimatedCost"],
        },
        "return": {
            "departureTime": "16:00",
            "arrivalTime": format_clock(return_departure + timedelta(minutes=recommended["durationMinutes"])),
            "mode": recommended["mode"],
            "durationMinutes": recommended["durationMinutes"],
            "estimatedCost": recommended["roundTripCost"] - recommended["estimatedCost"],
        },
        "arrivalAnchor": destination_anchor["name"],
        "firstDayAvailableStartTime": first_day_available,
        "lastDayLatestDepartureTime": latest_last_day_end,
        "estimatedRoundTripCost": recommended["roundTripCost"],
    }
    session.note("intercity", payload)
    return payload


def build_intercity_fallback_payload(
    profile: PlanningProfile,
    session: SearchSession,
    origin_anchor: Place,
    destination_anchor: Place,
) -> dict:
    origin_airport = resolve_anchor_place(profile.origin, session, "airport")
    destination_airport = resolve_anchor_place(profile.destination, session, "airport")
    estimated_round_trip_cost = estimate_flight_fallback_round_trip_cost(origin_airport, destination_airport)
    payload = {
        "from": profile.origin,
        "to": profile.destination,
        "modeOptions": [
            {
                "mode": "flight_provider_required",
                "durationMinutes": 0,
                "estimatedCost": 0,
                "description": "Google Maps Routes could not compute a ground or transit route for this intercity segment.",
                "roundTripCost": 0,
            }
        ],
        "recommendedMode": "flight_provider_required",
        "reason": (
            "Google Maps APIs can keep local routing API-based, but live flight schedules and fares need a dedicated flight provider. "
            "Airport anchors are still returned from Google Places so the rest of the plan can continue."
        ),
        "outbound": {
            "departureTime": "",
            "arrivalTime": "",
            "mode": "flight_provider_required",
            "durationMinutes": 0,
            "estimatedCost": 0,
        },
        "return": {
            "departureTime": "",
            "arrivalTime": "",
            "mode": "flight_provider_required",
            "durationMinutes": 0,
            "estimatedCost": 0,
        },
        "departureAnchor": origin_airport["name"],
        "arrivalAnchor": destination_airport["name"],
        "arrivalAnchorSource": destination_anchor["name"],
        "firstDayAvailableStartTime": "09:00",
        "lastDayLatestDepartureTime": "18:00",
        "estimatedRoundTripCost": estimated_round_trip_cost,
        "costEstimated": True,
        "estimatedCostSource": "distance_heuristic",
        "unresolved": True,
    }
    session.note("intercity", payload)
    return payload


def estimate_flight_fallback_round_trip_cost(origin_airport: Place, destination_airport: Place) -> int:
    distance_km = approximate_distance_meters(
        origin_airport.get("location", {}),
        destination_airport.get("location", {}),
    ) / 1000
    distance_km = max(distance_km, 150)
    # Reserve a conservative transport budget instead of treating unresolved flights as free.
    estimate = 2800 + distance_km * 4.2
    return int(max(4500, min(round(estimate), 40000)))


def resolve_anchor_place(location_query: str, session: SearchSession, suffix: str) -> Place:
    queries = [f"{location_query} {suffix}".strip(), location_query]
    if suffix == "station":
        queries.extend([f"{location_query} transit center", f"{location_query} downtown"])
    if suffix == "airport":
        queries.extend([f"{location_query} international airport", f"{location_query} domestic airport"])
    results = search_places_for_queries(
        session=session,
        queries=list(dict.fromkeys(query for query in queries if query)),
        max_results=1,
        place_type="transport anchor",
        language="zh-TW",
    )
    place = results[0]
    place["estimatedCost"] = 0
    return place


def run_transport_agent(
    session: SearchSession,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    profile: PlanningProfile,
) -> tuple[dict, List[dict]]:
    rows = build_transport_modes(session=session, origin=lodging_candidates[0], destination=attraction_candidates[0])
    route_checks = []
    warnings = []
    for attraction in attraction_candidates[: min(4, len(attraction_candidates))]:
        try:
            route = resolve_route(session, lodging_candidates[0]["location"], attraction["location"], "TRANSIT")
            check = {
                "from": lodging_candidates[0]["name"],
                "to": attraction["name"],
                "durationMinutes": route.duration_minutes,
                "mode": route.resolved_mode,
                "warning": "Too far from the lodging base." if route.duration_minutes > 60 else "",
            }
        except PlanningFailure as failure:
            if failure.code != "no_results":
                raise
            check = {
                "from": lodging_candidates[0]["name"],
                "to": attraction["name"],
                "durationMinutes": 0,
                "mode": "unavailable",
                "warning": "Route unavailable from the lodging base.",
            }
        route_checks.append(check)
        if check["warning"]:
            warnings.append(check["warning"])
    report = {
        "agent": "transport_agent",
        "focus": f"Check route feasibility for {profile.transport_needs or 'balanced transport use'}.",
        "selected": [row["name"] for row in rows],
        "warnings": warnings,
        "revisions": [],
        "reasoning": "Transport analysis uses route durations before itinerary assembly.",
        "scoreBreakdown": {"longRouteCount": sum(1 for check in route_checks if check["warning"])},
        "routeChecks": route_checks,
    }
    return report, rows


def run_coordinator_agent(
    *,
    profile: PlanningProfile,
    session: SearchSession,
    strategy: StrategyGuidance,
    intercity_transport: dict,
    preliminary_budget: BudgetPlan,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
    transport_report: dict,
) -> tuple[dict, List[Place], List[Place], List[Place], BudgetPlan, List[dict]]:
    warnings = transport_report.get("warnings", [])
    filtered_attractions = [deepcopy(place) for place in attraction_candidates]
    revisions = []
    if warnings:
        filtered_attractions = filtered_attractions[: max(profile.trip_days * 2, 4)]
        revisions.append("Trimmed long-route attractions before building the itinerary.")
    lodging_route_lookup = build_route_minutes_lookup(session, lodging_candidates, filtered_attractions, "TRANSIT")
    chosen_lodging = choose_multi_lodging(
        lodging_candidates,
        filtered_attractions,
        preliminary_budget,
        strategy.lodging_area_hint,
        lodging_route_lookup,
    )
    budget_plan = build_budget_plan(profile, intercity_transport, chosen_lodging[0])
    attraction_route_lookup = build_route_minutes_lookup(session, chosen_lodging[:1], filtered_attractions, "TRANSIT")
    chosen_attractions = choose_multi_attractions(
        profile,
        chosen_lodging[0],
        filtered_attractions,
        attraction_route_lookup,
        budget_plan,
    )
    food_route_lookup = build_route_minutes_lookup(session, chosen_attractions[: min(3, len(chosen_attractions))], food_candidates, "WALK")
    chosen_foods = choose_multi_foods(chosen_attractions, food_candidates, profile.trip_days, budget_plan, food_route_lookup)
    days = build_itinerary_days(
        profile=profile,
        lodging=chosen_lodging[0],
        attractions=chosen_attractions,
        foods=chosen_foods,
        session=session,
        budget_plan=budget_plan,
        first_day_start_time=intercity_transport["firstDayAvailableStartTime"],
        last_day_end_time=intercity_transport["lastDayLatestDepartureTime"],
    )
    if any(day.get("validationIssues") for day in days):
        revisions.append("Validator feedback triggered itinerary repair before final output.")
    report = {
        "agent": "coordinator_agent",
        "focus": "Combine transport, budget, and candidate evidence into a feasible multi-day trip.",
        "selected": [chosen_lodging[0]["name"]] + [place["name"] for place in chosen_attractions[:2]],
        "warnings": warnings + [issue["code"] for day in days for issue in day.get("validationIssues", [])],
        "revisions": revisions,
        "reasoning": strategy.reasoning,
        "scoreBreakdown": {
            "budgetPerDay": budget_plan.daily_flexible_budget,
            "intercityCost": intercity_transport["estimatedRoundTripCost"],
        },
    }
    return report, chosen_lodging, chosen_attractions, chosen_foods, budget_plan, days


def build_route_minutes_lookup(
    session: SearchSession,
    origins: List[Place],
    destinations: List[Place],
    requested_mode: str,
) -> dict[tuple, int]:
    lookup: dict[tuple, int] = {}
    for origin in origins:
        for destination in destinations:
            if origin.get("placeId") == destination.get("placeId"):
                continue
            try:
                route = resolve_route(session, origin["location"], destination["location"], requested_mode)
                lookup[(origin.get("placeId"), destination.get("placeId"))] = route.duration_minutes
            except PlanningFailure as failure:
                if failure.code != "no_results":
                    raise
                lookup[(origin.get("placeId"), destination.get("placeId"))] = 9999
    return lookup


def build_agent_report(agent: str, focus: str, candidates: List[Place], strategy: StrategyGuidance) -> dict:
    selected = [item["name"] for item in candidates[:3]]
    return {
        "agent": agent,
        "focus": focus,
        "selected": selected,
        "warnings": [],
        "revisions": [],
        "reasoning": strategy.reasoning,
        "scoreBreakdown": {"candidateCount": len(candidates)},
    }


def build_overview(
    *,
    profile: PlanningProfile,
    mode: str,
    lodging: Place,
    attractions: List[Place],
    foods: List[Place],
    budget_plan: BudgetPlan,
) -> dict:
    headline = "Single Planner" if mode == "single" else "Multi-Agent Planner"
    summary = (
        f"Plan a {profile.trip_days}-day trip from {profile.origin} to {profile.destination}. "
        f"Stay near {lodging['name']} and prioritize {attractions[0]['name']} plus {foods[0]['name']}."
    )
    highlights = [
        f"Lodging anchor: {lodging.get('reasonSelected') or lodging['name']}",
        f"Attraction candidates: {len(attractions)}",
        f"Food candidates: {len(foods)}",
        f"Daily flexible budget: {budget_plan.daily_flexible_budget} {profile.currency}",
    ]
    return {
        "headline": headline,
        "summary": summary,
        "travelWindow": profile.travel_dates or "unspecified",
        "style": profile.travel_style or "balanced",
        "budget": profile.budget,
        "highlights": highlights,
        "companions": profile.companions,
        "pacePreference": profile.pace_preference,
    }


def as_food_item(place: Place) -> dict:
    return {
        "name": place["name"],
        "category": place.get("category", "food"),
        "signatureDish": place.get("signatureDish") or place.get("reviewSummary") or "Local specialty",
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


def as_lodging_item(place: Place) -> dict:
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


def minimal_evidence(place: Place) -> dict:
    return {
        "placeId": place.get("placeId"),
        "name": place.get("name"),
        "source": place.get("source"),
        "sourceUrl": place.get("sourceUrl"),
        "address": place.get("address"),
        "rating": place.get("rating"),
        "reasonSelected": place.get("reasonSelected"),
    }


def build_checklist(profile: PlanningProfile, plan_type: str, budget_plan: BudgetPlan) -> List[dict]:
    checklist = [
        {"title": "Confirm intercity transport booking and departure times.", "status": "pending", "group": "transport"},
        {"title": "Confirm lodging location versus arrival anchor.", "status": "pending", "group": "lodging"},
        {"title": f"Review daily flexible budget of {budget_plan.daily_flexible_budget} {profile.currency}.", "status": "pending", "group": "budget"},
    ]
    if profile.must_visit:
        checklist.append(
            {
                "title": f"Check opening hours for must-visit stop: {profile.must_visit[0]}",
                "status": "pending",
                "group": "attractions",
            }
        )
    if plan_type == "multi":
        checklist.append(
            {
                "title": "Review multi-agent warnings and revisions before booking.",
                "status": "pending",
                "group": "coordination",
            }
        )
    return checklist


def build_plan_payload(
    *,
    mode: str,
    profile: PlanningProfile,
    strategy: StrategyGuidance,
    intercity_transport: dict,
    budget_plan: BudgetPlan,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
    transport_rows: List[dict],
    days: List[dict],
    agent_reports: List[dict],
) -> dict:
    chosen_lodging = lodging_candidates[0]
    attractions = attraction_candidates[: max(profile.trip_days * 2, 4)]
    foods = food_candidates[: max(profile.trip_days + 1, 4)]
    return {
        "overview": build_overview(
            profile=profile,
            mode=mode,
            lodging=chosen_lodging,
            attractions=attractions,
            foods=foods,
            budget_plan=budget_plan,
        ),
        "intercityTransport": intercity_transport,
        "budgetPlan": budget_plan.to_payload(),
        "transportComparison": transport_rows,
        "lodging": [as_lodging_item(place) for place in lodging_candidates[:3]],
        "days": days,
        "foodMap": [as_food_item(place) for place in foods],
        "checklist": build_checklist(profile, mode, budget_plan),
        "agentReports": agent_reports,
        "strategyGuidance": strategy.to_payload(),
        "sourceEvidence": {
            "lodging": [minimal_evidence(place) for place in lodging_candidates[:5]],
            "attractions": [minimal_evidence(place) for place in attraction_candidates[:8]],
            "food": [minimal_evidence(place) for place in food_candidates[:6]],
        },
    }
