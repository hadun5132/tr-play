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
    DiscussionRound,
    FlightSegment,
    Place,
    PlanningBrief,
    PlanningFailure,
    PlanningProfile,
    SearchSession,
    StrategyGuidance,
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
        brief = run_brief_agent(profile, session)
        strategy = run_strategy_agent(profile, session)
        session.step(
            "strategy_completed",
            usedLlm=strategy.used_llm,
            fallbackTriggered=strategy.fallback_triggered,
            summary=f"單方案草稿已完成，目標是在 {brief.nightly_return_by} 前回到住宿點。",
        )

        lodging_candidates = run_lodging_agent(profile, session, strategy)
        session.step("lodging_candidates_selected", count=len(lodging_candidates))
        attraction_candidates = run_attraction_agent(profile, session, strategy)
        session.step("attraction_candidates_selected", count=len(attraction_candidates))
        food_candidates = run_food_agent(profile, session, strategy)
        session.step("food_candidates_selected", count=len(food_candidates))

        intercity_transport = run_intercity_transport_agent(profile, session)
        session.step("intercity_transport_selected", mode=intercity_transport["recommendedMode"])

        chosen_attractions = attraction_candidates[: max(profile.trip_days * 2, 4)]
        chosen_foods = food_candidates[: max(profile.trip_days * 4, 15)]
        days = build_itinerary_days(
            profile=profile,
            lodging=lodging_candidates[0],
            attractions=chosen_attractions,
            foods=chosen_foods,
            session=session,
            first_day_start_time=intercity_transport["firstDayAvailableStartTime"],
            last_day_end_time=intercity_transport["lastDayLatestDepartureTime"],
        )
        session.step("itinerary_built", dayCount=len(days))

        revisions = collect_revision_notes(days, intercity_transport)
        if revisions:
            session.record_repair("單方案已依照驗證結果與跨城交通條件做過修補。")

        plan = build_plan_payload(
            mode="single",
            profile=profile,
            strategy=strategy,
            brief=brief,
            intercity_transport=intercity_transport,
            lodging_candidates=lodging_candidates,
            attraction_candidates=chosen_attractions,
            food_candidates=chosen_foods,
            transport_rows=build_transport_modes(
                session=session,
                origin=lodging_candidates[0],
                destination=chosen_attractions[0] if chosen_attractions else lodging_candidates[0],
            ),
            days=days,
            agent_reports=[
                {
                    "agent": "single_llm",
                    "focus": "先生成主要行程，再用真實資料與驗證結果修正。",
                    "selected": [lodging_candidates[0]["name"]]
                    + [place["name"] for place in chosen_attractions[:2]]
                    + [place["name"] for place in chosen_foods[:2]],
                    "warnings": [],
                    "revisions": revisions,
                    "reasoning": brief.reasoning,
                    "scoreBreakdown": {
                        "llmUsed": strategy.used_llm,
                        "fallback": strategy.fallback_triggered,
                        "nightlyReturnBy": brief.nightly_return_by,
                    },
                }
            ],
            rationale_lines=build_single_plan_rationale(brief, strategy, intercity_transport, days),
            unresolved_items=build_unresolved_items(intercity_transport, days),
            flight_segments=build_flight_segments(intercity_transport),
            discussion_summary=[],
            differences_from_single=[],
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
        brief = run_brief_agent(profile, session)
        strategy = run_strategy_agent(profile, session)
        session.step(
            "strategy_completed",
            usedLlm=strategy.used_llm,
            fallbackTriggered=strategy.fallback_triggered,
            summary="已先完成基礎規劃方向，接著進入雙模型討論。",
        )

        # 備選方案不是重跑一個完全獨立的世界，
        # 而是先拿推薦方案當草稿，再用雙模型討論把節奏與動線修成另一種風格。
        base_plan, _ = single_agent_plan(request_data, registry)
        discussion = run_discussion_agent(profile, session, base_plan)

        intercity_transport = run_intercity_transport_agent(profile, session)
        session.step("intercity_transport_selected", mode=intercity_transport["recommendedMode"])
        lodging_candidates = run_lodging_agent(profile, session, strategy)
        session.step("lodging_candidates_selected", count=len(lodging_candidates))
        attraction_candidates = run_attraction_agent(profile, session, strategy)
        session.step("attraction_candidates_selected", count=len(attraction_candidates))
        food_candidates = run_food_agent(profile, session, strategy)
        session.step("food_candidates_selected", count=len(food_candidates))

        transport_report, transport_rows = run_transport_agent(session, lodging_candidates, attraction_candidates, profile)
        session.step("transport_analysis_completed", warningCount=len(transport_report.get("warnings", [])))

        coordinator_report, chosen_lodging, chosen_attractions, chosen_foods, days = run_coordinator_agent(
            profile=profile,
            session=session,
            strategy=strategy,
            intercity_transport=intercity_transport,
            lodging_candidates=lodging_candidates,
            attraction_candidates=attraction_candidates,
            food_candidates=food_candidates,
            transport_report=transport_report,
            plan_variant=discussion.get("paceAdjustment", "balanced"),
        )
        session.step("coordination_completed", revisionCount=len(coordinator_report.get("revisions", [])))
        if coordinator_report.get("revisions") or build_unresolved_items(intercity_transport, days):
            session.record_repair("備選方案已根據雙模型討論與驗證結果重新整理。")

        plan = build_plan_payload(
            mode="multi",
            profile=profile,
            strategy=strategy,
            brief=brief,
            intercity_transport=intercity_transport,
            lodging_candidates=chosen_lodging,
            attraction_candidates=chosen_attractions,
            food_candidates=chosen_foods,
            transport_rows=transport_rows,
            days=days,
            agent_reports=[
                build_agent_report("planner_llm", "維持旅行感、在地感與整體完整性。", [], strategy),
                build_agent_report("critic_llm", "挑出太晚回住宿、繞路與不順的安排。", [], strategy),
                build_agent_report("lodging_agent", "找出交通方便、適合作為住宿基地的位置。", lodging_candidates, strategy),
                build_agent_report("attraction_agent", "收集能與每日節奏相容的景點。", attraction_candidates, strategy),
                build_agent_report("food_agent", "收集順路且有記憶點的餐廳。", food_candidates, strategy),
                transport_report,
                coordinator_report,
            ],
            rationale_lines=build_multi_plan_rationale(brief, discussion, coordinator_report, days),
            unresolved_items=build_unresolved_items(intercity_transport, days),
            flight_segments=build_flight_segments(intercity_transport),
            discussion_summary=[round_item["summary"] for round_item in discussion.get("rounds", [])],
            differences_from_single=build_differences_from_single(base_plan, discussion, chosen_lodging, chosen_foods),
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


def profile_payload_from_profile(profile: PlanningProfile) -> dict:
    return {
        "origin": profile.origin,
        "destination": profile.destination,
        "tripDays": profile.trip_days,
        "travelStyle": profile.travel_style,
        "transportNeeds": profile.transport_needs,
        "mustVisit": profile.must_visit,
        "mustEat": profile.must_eat,
        "pacePreference": profile.pace_preference,
        "companions": profile.companions,
        "stayNeeds": profile.stay_needs,
    }


def run_brief_agent(profile: PlanningProfile, session: SearchSession) -> PlanningBrief:
    hints = {
        "lodging": [f"{profile.destination} 交通方便住宿", profile.stay_needs or f"{profile.destination} 市中心飯店"],
        "attractions": profile.must_visit or [f"{profile.destination} 代表景點"],
        "food": profile.must_eat or [f"{profile.destination} 在地美食"],
        "transport": [profile.transport_needs or f"{profile.destination} 大眾運輸"],
    }
    fallback = PlanningBrief(
        summary=f"{profile.destination} {profile.trip_days} 天行程，重點是每天都能合理收尾並回到住宿點。",
        planning_style=profile.travel_style or "平衡慢遊",
        pacing=profile.pace_preference or "balanced",
        nightly_return_by="21:00" if profile.pace_preference != "dense" else "21:30",
        candidate_hints=hints,
        reasoning="預設規劃會以單一住宿基地為核心，避免每天一直換區跑。",
    )
    llm_provider = getattr(session.registry, "llm", None)
    if llm_provider is None or not getattr(llm_provider, "enabled", False) or not hasattr(llm_provider, "build_brief"):
        session.record_brief(fallback)
        return fallback
    try:
        raw = llm_provider.build_brief(profile_payload_from_profile(profile))
        brief = PlanningBrief(
            summary=str(raw.get("summary") or fallback.summary),
            planning_style=str(raw.get("planningStyle") or fallback.planning_style),
            pacing=str(raw.get("pacing") or fallback.pacing),
            nightly_return_by=str(raw.get("nightlyReturnBy") or fallback.nightly_return_by),
            candidate_hints={
                "lodging": list((raw.get("candidateHints") or {}).get("lodging") or fallback.candidate_hints["lodging"]),
                "attractions": list((raw.get("candidateHints") or {}).get("attractions") or fallback.candidate_hints["attractions"]),
                "food": list((raw.get("candidateHints") or {}).get("food") or fallback.candidate_hints["food"]),
                "transport": list((raw.get("candidateHints") or {}).get("transport") or fallback.candidate_hints["transport"]),
            },
            reasoning=str(raw.get("reasoning") or fallback.reasoning),
        )
        session.record_brief(brief)
        return brief
    except ProviderFailure as failure:
        session.record_error(failure)
        session.record_brief(fallback)
        return fallback


def run_strategy_agent(profile: PlanningProfile, session: SearchSession) -> StrategyGuidance:
    fallback = build_default_strategy(profile)
    llm_provider = getattr(session.registry, "llm", None)
    if llm_provider is None or not getattr(llm_provider, "enabled", False):
        session.record_strategy(fallback)
        return fallback

    try:
        raw = llm_provider.plan_strategy(profile_payload_from_profile(profile))
        strategy = StrategyGuidance(
            search_topics=list(raw.get("searchTopics") or fallback.search_topics),
            exclude_terms=list(raw.get("excludeTerms") or []),
            transport_strategy=str(raw.get("transportStrategy") or fallback.transport_strategy),
            lodging_area_hint=str(raw.get("lodgingAreaHint") or fallback.lodging_area_hint),
            search_keywords={
                "lodging": list((raw.get("searchKeywords") or {}).get("lodging") or fallback.search_keywords["lodging"]),
                "attractions": list((raw.get("searchKeywords") or {}).get("attractions") or fallback.search_keywords["attractions"]),
                "food": list((raw.get("searchKeywords") or {}).get("food") or fallback.search_keywords["food"]),
                "transport": list((raw.get("searchKeywords") or {}).get("transport") or fallback.search_keywords["transport"]),
            },
            reasoning=str(raw.get("reasoning") or fallback.reasoning),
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
    lodging_queries = strategy.search_keywords.get("lodging") or [f"{profile.destination} 交通方便住宿"]
    queries = list(dict.fromkeys(lodging_queries + [f"{profile.destination} {profile.stay_needs}".strip()]))
    lodging = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=8,
        place_type="lodging",
        language=profile.language,
    )
    top_lodging = top_places(lodging, limit=4, exclude_terms=strategy.exclude_terms)
    if not top_lodging:
        top_lodging = top_places(lodging, limit=4)
    for index, place in enumerate(top_lodging):
        summary = build_web_summary(f"{place['name']} {profile.destination} hotel location review", session)
        top_lodging[index] = enrich_reason(place, summary)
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
        max_results=max(profile.trip_days + 6, 8),
        place_type="attraction",
        language=profile.language,
    )
    top_attractions = top_places(
        attractions,
        limit=max(profile.trip_days * 2 + 2, 6),
        required_terms=profile.must_visit,
        exclude_terms=strategy.exclude_terms,
    )
    if not top_attractions:
        top_attractions = top_places(attractions, limit=max(profile.trip_days * 2 + 2, 6))
    for index, place in enumerate(top_attractions):
        summary = build_web_summary(f"{place['name']} {profile.destination} best time to visit", session)
        top_attractions[index] = enrich_reason(place, summary)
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
        max_results=max(profile.trip_days * 5, 15),
        place_type="food",
        language=profile.language,
    )
    top_foods = top_places(
        foods,
        limit=max(profile.trip_days * 4, 15),
        required_terms=profile.must_eat,
        exclude_terms=strategy.exclude_terms,
    )
    if not top_foods:
        top_foods = top_places(foods, limit=max(profile.trip_days * 4, 15))
    for index, place in enumerate(top_foods):
        summary = build_web_summary(f"{place['name']} {profile.destination} menu highlight", session)
        top_foods[index] = enrich_reason(place, summary)
        top_foods[index]["signatureDish"] = place.get("reviewSummary") or "推薦招牌"
    return top_foods


def run_discussion_agent(profile: PlanningProfile, session: SearchSession, base_plan: dict) -> dict:
    fallback_rounds = [
        DiscussionRound(
            role="planner_llm",
            stance="preserve_trip_feel",
            summary="先保留主方案的旅行感與代表性景點，不要把行程修到只剩趕路。",
            decisions=["維持主要區域聚焦", "每天保留午餐與晚餐"],
        ),
        DiscussionRound(
            role="critic_llm",
            stance="challenge_friction",
            summary="優先拿掉太晚回住宿、折返繞路與過度緊湊的安排。",
            decisions=["減少第一天的塞車式行程", "讓每天結束時間更合理"],
        ),
    ]
    llm_provider = getattr(session.registry, "llm", None)
    if llm_provider is None or not getattr(llm_provider, "enabled", False) or not hasattr(llm_provider, "discuss_alternative"):
        for round_item in fallback_rounds:
            session.record_discussion_round(round_item)
        return {
            "rounds": [item.to_payload() for item in fallback_rounds],
            "alternativeStyle": "舒適優先",
            "paceAdjustment": "slow",
            "foodEmphasis": "順路且有代表性的餐廳",
            "neighborhoodPreference": profile.destination,
            "summary": "備選方案會刻意放慢節奏，優先消除不必要的折返與壓力。",
            "rationale": "先沿用主方案骨架，再把太趕、太散、太晚的地方修順。",
        }
    try:
        raw = llm_provider.discuss_alternative(base_plan=base_plan, profile_payload=profile_payload_from_profile(profile))
        rounds = []
        for item in raw.get("rounds") or []:
            round_item = DiscussionRound(
                role=str(item.get("role") or "planner_llm"),
                stance=str(item.get("stance") or "review"),
                summary=str(item.get("summary") or ""),
                decisions=[str(decision) for decision in item.get("decisions") or []],
            )
            rounds.append(round_item)
            session.record_discussion_round(round_item)
        if not rounds:
            for round_item in fallback_rounds:
                session.record_discussion_round(round_item)
            rounds = fallback_rounds
        return {
            "rounds": [item.to_payload() for item in rounds],
            "alternativeStyle": str(raw.get("alternativeStyle") or "舒適優先"),
            "paceAdjustment": str(raw.get("paceAdjustment") or "slow"),
            "foodEmphasis": str(raw.get("foodEmphasis") or "順路且有代表性的餐廳"),
            "neighborhoodPreference": str(raw.get("neighborhoodPreference") or profile.destination),
            "summary": str(raw.get("summary") or "備選方案更重視節奏順暢與每天收尾的合理性。"),
            "rationale": str(raw.get("rationale") or "雙模型討論後，會優先修掉容易讓人感到疲累的安排。"),
        }
    except ProviderFailure as failure:
        session.record_error(failure)
        for round_item in fallback_rounds:
            session.record_discussion_round(round_item)
        return {
            "rounds": [item.to_payload() for item in fallback_rounds],
            "alternativeStyle": "舒適優先",
            "paceAdjustment": "slow",
            "foodEmphasis": "在地順路餐廳優先",
            "neighborhoodPreference": profile.destination,
            "summary": "備選方案會放慢節奏，移除可以避免的折返與壓力。",
            "rationale": "先保留主方案骨架，再把不順、太晚、太繞的地方磨順。",
        }


def run_intercity_transport_agent(profile: PlanningProfile, session: SearchSession) -> dict:
    origin_anchor = resolve_anchor_place(profile.origin, session, "station")
    destination_anchor = resolve_anchor_place(profile.destination, session, "station")
    try:
        outbound_options = [
            row for row in build_transport_modes(session=session, origin=origin_anchor, destination=destination_anchor) if row["name"] != "步行"
        ]
        return_options = [
            row for row in build_transport_modes(session=session, origin=destination_anchor, destination=origin_anchor) if row["name"] != "步行"
        ]
    except PlanningFailure as failure:
        if failure.code != "no_results":
            raise
        return build_intercity_fallback_payload(profile, session, origin_anchor, destination_anchor)

    if not any(row.get("availability") == "available" for row in outbound_options + return_options):
        return build_intercity_fallback_payload(profile, session, origin_anchor, destination_anchor)

    combined_options = []
    for outbound, inbound in zip(outbound_options, return_options):
        combined_options.append(
            {
                "mode": outbound["name"],
                "durationMinutes": outbound["durationMinutes"],
                "routeMinutes": outbound["durationMinutes"] + inbound["durationMinutes"],
                "description": f"{profile.origin} 到 {profile.destination}，建議使用 {outbound['name']}",
            }
        )

    recommended = min(combined_options, key=lambda option: option["routeMinutes"])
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
        "reason": "以總移動時間與第一天、最後一天的可用時段為主，挑出較合理的跨城方式。",
        "outbound": {
            "departureTime": "07:30",
            "arrivalTime": format_clock(outbound_arrival),
            "mode": recommended["mode"],
            "durationMinutes": recommended["durationMinutes"],
        },
        "return": {
            "departureTime": "16:00",
            "arrivalTime": format_clock(return_departure + timedelta(minutes=recommended["durationMinutes"])),
            "mode": recommended["mode"],
            "durationMinutes": recommended["durationMinutes"],
        },
        "departureAnchor": origin_anchor["name"],
        "arrivalAnchor": destination_anchor["name"],
        "firstDayAvailableStartTime": first_day_available,
        "lastDayLatestDepartureTime": latest_last_day_end,
        "unresolved": False,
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
    payload = {
        "from": profile.origin,
        "to": profile.destination,
        "modeOptions": [
            {
                "mode": "flight_provider_required",
                "durationMinutes": 0,
                "description": "目前無法直接用地面交通或大眾運輸完成這段跨城移動。",
            }
        ],
        "recommendedMode": "flight_provider_required",
        "reason": (
            "目前仍能用 Google Maps 處理城市內動線，但跨國或長距離航班還需要專門的航班資料來源。"
            "系統會先提供機場錨點，讓整體行程可以繼續排下去。"
        ),
        "outbound": {"departureTime": "", "arrivalTime": "", "mode": "flight_provider_required", "durationMinutes": 0},
        "return": {"departureTime": "", "arrivalTime": "", "mode": "flight_provider_required", "durationMinutes": 0},
        "departureAnchor": origin_airport["name"],
        "arrivalAnchor": destination_airport["name"],
        "arrivalAnchorSource": destination_anchor["name"],
        "firstDayAvailableStartTime": "09:00",
        "lastDayLatestDepartureTime": "18:00",
        "unresolved": True,
    }
    session.note("intercity", payload)
    return payload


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
    return results[0]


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
                "warning": "距離住宿基地偏遠。" if route.duration_minutes > 60 else "",
            }
        except PlanningFailure as failure:
            if failure.code != "no_results":
                raise
            check = {
                "from": lodging_candidates[0]["name"],
                "to": attraction["name"],
                "durationMinutes": 0,
                "mode": "unavailable",
                "warning": "從住宿基地前往此地的路線目前無法取得。",
            }
        route_checks.append(check)
        if check["warning"]:
            warnings.append(check["warning"])
    report = {
        "agent": "transport_agent",
        "focus": f"檢查 {profile.transport_needs or '平衡移動方式'} 的動線可行性。",
        "selected": [row["name"] for row in rows],
        "warnings": warnings,
        "revisions": [],
        "reasoning": "在真正排日程前，先看住宿基地到景點的移動是否合理。",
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
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
    transport_report: dict,
    plan_variant: str = "balanced",
) -> tuple[dict, List[Place], List[Place], List[Place], List[dict]]:
    warnings = transport_report.get("warnings", [])
    filtered_attractions = [deepcopy(place) for place in attraction_candidates]
    revisions = []

    # coordinator 的責任是把「候選資料」收斂成真正能落地的每日安排，
    # 所以它會先處理過遠、過滿，再交給 itinerary builder 去排每一天。
    if warnings:
        filtered_attractions = filtered_attractions[: max(profile.trip_days * 2, 4)]
        revisions.append("先移除過遠的景點，再進行排程。")
    if plan_variant == "slow":
        filtered_attractions = filtered_attractions[: max(profile.trip_days + 2, 4)]
        revisions.append("降低停點密度，讓每天回住宿的時間更合理。")
    elif plan_variant == "dense":
        filtered_attractions = filtered_attractions[: max(profile.trip_days * 2, 5)]

    lodging_route_lookup = build_route_minutes_lookup(session, lodging_candidates, filtered_attractions, "TRANSIT")
    chosen_lodging = choose_multi_lodging(
        lodging_candidates,
        filtered_attractions,
        strategy.lodging_area_hint,
        lodging_route_lookup,
    )
    attraction_route_lookup = build_route_minutes_lookup(session, chosen_lodging[:1], filtered_attractions, "TRANSIT")
    chosen_attractions = choose_multi_attractions(profile, chosen_lodging[0], filtered_attractions, attraction_route_lookup)
    food_route_lookup = build_route_minutes_lookup(session, chosen_attractions[: min(3, len(chosen_attractions))], food_candidates, "WALK")
    chosen_foods = choose_multi_foods(chosen_attractions, food_candidates, profile.trip_days, food_route_lookup)

    days = build_itinerary_days(
        profile=profile,
        lodging=chosen_lodging[0],
        attractions=chosen_attractions,
        foods=chosen_foods,
        session=session,
        first_day_start_time=intercity_transport["firstDayAvailableStartTime"],
        last_day_end_time=intercity_transport["lastDayLatestDepartureTime"],
    )
    if any(day.get("validationIssues") for day in days):
        revisions.append("已依照驗證結果修正最終行程。")

    report = {
        "agent": "coordinator_agent",
        "focus": "把交通、回住宿時間與候選地點整合成可落地的多日行程。",
        "selected": [chosen_lodging[0]["name"]] + [place["name"] for place in chosen_attractions[:2]],
        "warnings": warnings + [issue["code"] for day in days for issue in day.get("validationIssues", [])],
        "revisions": revisions,
        "reasoning": strategy.reasoning,
        "scoreBreakdown": {
            "nightlyReturnBy": "21:00",
            "warningCount": len(warnings),
        },
    }
    return report, chosen_lodging, chosen_attractions, chosen_foods, days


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
    return {
        "agent": agent,
        "focus": focus,
        "selected": [item["name"] for item in candidates[:3]],
        "warnings": [],
        "revisions": [],
        "reasoning": strategy.reasoning,
        "scoreBreakdown": {"candidateCount": len(candidates)},
    }


def build_overview(
    *,
    profile: PlanningProfile,
    mode: str,
    brief: PlanningBrief,
    lodging: Place,
    attractions: List[Place],
    foods: List[Place],
) -> dict:
    headline = "推薦方案" if mode == "single" else "備選方案"
    attraction_name = attractions[0]["name"] if attractions else lodging["name"]
    food_name = foods[0]["name"] if foods else lodging["name"]
    summary = (
        f"{brief.summary} 住宿會以 {lodging['name']} 為基地，"
        f"主要圍繞 {attraction_name} 與 {food_name} 來安排動線。"
    )
    return {
        "headline": headline,
        "summary": summary,
        "travelWindow": profile.travel_dates or "未提供",
        "style": brief.planning_style or profile.travel_style or "平衡慢遊",
        "highlights": [
            f"目標回住宿時間：{brief.nightly_return_by}",
            f"住宿基地：{lodging.get('reasonSelected') or lodging['name']}",
            f"規劃節奏：{brief.planning_style} / {brief.pacing}",
            f"主要交通思路：{brief.candidate_hints.get('transport', ['大眾運輸'])[0]}",
        ],
        "companions": profile.companions,
        "pacePreference": brief.pacing or profile.pace_preference,
    }


def as_food_item(place: Place) -> dict:
    return {
        "name": place["name"],
        "category": place.get("category", "food"),
        "signatureDish": place.get("signatureDish") or place.get("reviewSummary") or "推薦招牌",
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


def build_checklist(profile: PlanningProfile, plan_type: str) -> List[dict]:
    checklist = [
        {"title": "確認跨城交通與出發時間。", "status": "pending", "group": "transport"},
        {"title": "確認住宿位置是否方便銜接抵達點。", "status": "pending", "group": "lodging"},
        {"title": "檢查每日回住宿時間，避免行程收得太晚。", "status": "pending", "group": "timing"},
    ]
    if profile.must_visit:
        checklist.append({"title": f"確認必去景點的開放時間：{profile.must_visit[0]}", "status": "pending", "group": "attractions"})
    if plan_type == "multi":
        checklist.append({"title": "確認雙模型討論後的修正與提醒。", "status": "pending", "group": "coordination"})
    return checklist


def collect_revision_notes(days: List[dict], intercity_transport: dict) -> List[str]:
    notes = []
    if intercity_transport.get("recommendedMode") == "flight_provider_required":
        notes.append("跨國或長距離移動先以待確認航段保留，方便後續手動補票。")
    issue_count = sum(len(day.get("validationIssues", [])) for day in days)
    if issue_count:
        notes.append(f"驗證流程共標出 {issue_count} 個提醒，建議在出發前再檢查一次。")
    return notes


def build_unresolved_items(intercity_transport: dict, days: List[dict]) -> List[str]:
    unresolved = []
    if intercity_transport.get("unresolved"):
        unresolved.append("請自行確認航班或長距離交通的實際班次與訂票時間。")
    if any(day.get("validationIssues") for day in days):
        unresolved.append("請先檢查被標記的每日行程提醒，再決定是否直接照表執行。")
    return unresolved


def build_flight_segments(intercity_transport: dict) -> List[dict]:
    if intercity_transport.get("recommendedMode") != "flight_provider_required":
        return []
    return [
        FlightSegment(
            mode="flight",
            departure_anchor=str(intercity_transport.get("departureAnchor") or intercity_transport.get("from") or ""),
            arrival_anchor=str(intercity_transport.get("arrivalAnchor") or intercity_transport.get("to") or ""),
            booking_required=True,
            notes=str(intercity_transport.get("reason") or ""),
        ).to_payload()
    ]


def build_feasibility_checks(days: List[dict], intercity_transport: dict, brief: PlanningBrief) -> dict:
    issues = [issue for day in days for issue in day.get("validationIssues", [])]
    return {
        "passed": not any(issue.get("severity") == "error" for issue in issues),
        "issueCount": len(issues),
        "nightlyReturnBy": brief.nightly_return_by,
        "crossBorderRequiresBooking": bool(intercity_transport.get("unresolved")),
        "issues": issues[:10],
    }


def build_single_plan_rationale(brief: PlanningBrief, strategy: StrategyGuidance, intercity_transport: dict, days: List[dict]) -> List[str]:
    lines = [brief.reasoning, f"交通策略：{strategy.transport_strategy}", f"目標回住宿時間：{brief.nightly_return_by}"]
    if intercity_transport.get("recommendedMode") == "flight_provider_required":
        lines.append("長距離移動先保留為待確認航段，避免把不存在的班次硬塞進行程。")
    if any(day.get("validationIssues") for day in days):
        lines.append("行程已依照驗證結果收斂，盡量避免太晚回住宿與過度繞路。")
    return lines


def build_multi_plan_rationale(brief: PlanningBrief, discussion: dict, coordinator_report: dict, days: List[dict]) -> List[str]:
    lines = [str(discussion.get("summary") or ""), str(discussion.get("rationale") or ""), brief.reasoning]
    lines.extend(coordinator_report.get("revisions", [])[:2])
    if any(day.get("validationIssues") for day in days):
        lines.append("備選方案已根據驗證提醒再收斂一次，動線會更順。")
    return [line for line in lines if line]


def build_differences_from_single(
    base_plan: dict,
    discussion: dict,
    chosen_lodging: List[Place],
    chosen_foods: List[Place],
) -> List[str]:
    differences = [
        f"風格差異：{discussion.get('alternativeStyle') or '舒適優先'}",
        f"節奏調整：{discussion.get('paceAdjustment') or 'slow'}",
        f"住宿基地：{chosen_lodging[0]['name']}",
        f"美食重點：{discussion.get('foodEmphasis') or chosen_foods[0]['name']}",
        "動線取向：更重視順路與較早回住宿。",
    ]
    single_headline = base_plan.get("overview", {}).get("headline")
    if single_headline:
        differences.append(f"比較基準：{single_headline}")
    return differences


def build_plan_payload(
    *,
    mode: str,
    profile: PlanningProfile,
    strategy: StrategyGuidance,
    brief: PlanningBrief,
    intercity_transport: dict,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
    transport_rows: List[dict],
    days: List[dict],
    agent_reports: List[dict],
    rationale_lines: List[str],
    unresolved_items: List[str],
    flight_segments: List[dict],
    discussion_summary: List[str],
    differences_from_single: List[str],
) -> dict:
    chosen_lodging = lodging_candidates[0]
    attractions = attraction_candidates[: max(profile.trip_days * 2, 4)]
    foods = food_candidates[: max(profile.trip_days * 4, 15)]
    return {
        "overview": build_overview(
            profile=profile,
            mode=mode,
            brief=brief,
            lodging=chosen_lodging,
            attractions=attractions,
            foods=foods,
        ),
        "intercityTransport": intercity_transport,
        "transportComparison": transport_rows,
        "lodging": [as_lodging_item(place) for place in lodging_candidates[:3]],
        "days": days,
        "foodMap": [as_food_item(place) for place in foods],
        "checklist": build_checklist(profile, mode),
        "agentReports": agent_reports,
        "strategyGuidance": strategy.to_payload(),
        "planningBrief": brief.to_payload(),
        "planRationale": rationale_lines,
        "unresolvedItems": unresolved_items,
        "flightSegments": flight_segments,
        "feasibilityChecks": build_feasibility_checks(days, intercity_transport, brief),
        "discussionSummary": discussion_summary,
        "differencesFromSingle": differences_from_single,
        "sourceEvidence": {
            "lodging": [minimal_evidence(place) for place in lodging_candidates[:5]],
            "attractions": [minimal_evidence(place) for place in attraction_candidates[:8]],
            "food": [minimal_evidence(place) for place in food_candidates[:15]],
        },
    }
