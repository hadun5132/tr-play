from __future__ import annotations  # 允許前向型別提示

"""Planner orchestration entrypoints used by the single and multi planner wrappers."""  # 規劃主流程入口

from typing import List, Tuple

from .itinerary_builder import build_itinerary_days, build_transport_modes
from .place_selection import (
    build_web_summary,
    choose_multi_attractions,
    choose_multi_foods,
    choose_multi_lodging,
    enrich_reason,
    scoped_queries,
    search_places_for_queries,
    top_places,
)
from .planning_models import Place, PlanningProfile, SearchSession, build_request_profile, maps_search_url


def single_agent_plan(request_data: dict, registry) -> Tuple[dict, dict]:
    """Run the simpler planning pipeline in one pass over shared search results."""

    # Single-agent mode keeps one shared candidate pool and selects directly from it.
    profile = build_request_profile(request_data)  # 正規化前端輸入
    session = SearchSession("single", registry)  # 建立單 agent 搜尋紀錄

    attractions = search_places_for_queries(  # 先搜景點候選
        session=session,
        queries=scoped_queries(profile.destination, profile.must_visit, f"top attractions in {profile.destination}"),
        max_results=max(profile.trip_days + 2, 5),
        place_type="景點",
        language=profile.language,
    )
    foods = search_places_for_queries(  # 再搜餐廳候選
        session=session,
        queries=scoped_queries(profile.destination, profile.must_eat, f"best restaurants in {profile.destination}"),
        max_results=max(profile.trip_days + 2, 5),
        place_type="餐廳",
        language=profile.language,
    )
    lodging = search_places_for_queries(  # 最後搜住宿候選
        session=session,
        queries=[f"hotels in {profile.destination} {profile.stay_needs}".strip()],
        max_results=4,
        place_type="住宿",
        language=profile.language,
    )

    top_attractions = [  # 幫景點補上網頁摘要證據
        enrich_reason(place, build_web_summary(f"{place['name']} {profile.destination} highlights", session))
        for place in top_places(attractions, limit=max(profile.trip_days * 2, 4), required_terms=profile.must_visit)
    ]
    top_foods = [  # 幫餐廳補上網頁摘要證據
        enrich_reason(place, build_web_summary(f"{place['name']} {profile.destination} signature dishes", session))
        for place in top_places(foods, limit=max(profile.trip_days + 1, 4), required_terms=profile.must_eat)
    ]
    top_lodging = [  # 幫住宿補上網頁摘要證據
        enrich_reason(place, build_web_summary(f"{place['name']} {profile.destination} hotel review", session))
        for place in top_places(lodging, limit=3)
    ]

    # The single planner still benefits from validator-backed itinerary building; it simply
    # skips the extra candidate coordination phase used by the multi planner.
    plan = build_plan_payload(  # 直接用同一批候選組成完整行程
        mode="single",
        profile=profile,
        lodging_candidates=top_lodging,
        attraction_candidates=top_attractions,
        food_candidates=top_foods,
        days=build_itinerary_days(
            profile=profile,
            lodging=top_lodging[0],
            attractions=top_attractions,
            foods=top_foods,
            session=session,
        ),
        transport_rows=build_transport_modes(session=session, origin=top_lodging[0], destination=top_attractions[0]),
        agent_reports=[
            {
                "agent": "single_planner",
                "focus": "以單一路徑完成搜尋、選點、排程與驗證。",
                "candidateCount": len(top_attractions) + len(top_foods) + len(top_lodging),
                "selected": [top_lodging[0]["name"], top_attractions[0]["name"], top_foods[0]["name"]],
                "rejectedSummary": "優先排除距離過遠、評分較低或主題重複的候選。",
            }
        ],
    )
    return plan, session.to_meta()  # 回傳行程與搜尋 metadata


def multi_agent_plan(request_data: dict, registry) -> Tuple[dict, dict]:
    """Run the coordinated planning pipeline with domain-specific candidate passes."""

    # Multi-agent mode splits discovery and coordination into specialized planning stages.
    profile = build_request_profile(request_data)  # 正規化前端輸入
    session = SearchSession("multi", registry)  # 建立多 agent 搜尋紀錄

    lodging_candidates = run_lodging_agent(profile, session)  # 住宿 agent
    attraction_candidates = run_attraction_agent(profile, session)  # 景點 agent
    food_candidates = run_food_agent(profile, session)  # 美食 agent
    transport_report, transport_rows = run_transport_agent(session, lodging_candidates, attraction_candidates, profile)  # 交通 agent
    coordinator_report, chosen_lodging, chosen_attractions, chosen_foods, days = run_coordinator_agent(
        profile, session, lodging_candidates, attraction_candidates, food_candidates
    )

    plan = build_plan_payload(  # 組出與 single 相同格式的結果
        mode="multi",
        profile=profile,
        lodging_candidates=chosen_lodging,
        attraction_candidates=chosen_attractions,
        food_candidates=chosen_foods,
        days=days,
        transport_rows=transport_rows,
        agent_reports=[
            build_agent_report("lodging_agent", "住宿查詢與排序", lodging_candidates),
            build_agent_report("attraction_agent", "景點查詢與聚類", attraction_candidates),
            build_agent_report("food_agent", "餐廳查詢與收斂", food_candidates),
            transport_report,
            coordinator_report,
        ],
    )
    return plan, session.to_meta()  # 回傳行程與搜尋 metadata


def run_lodging_agent(profile: PlanningProfile, session: SearchSession) -> List[Place]:
    """Collect lodging candidates near the target city core and attach lightweight evidence."""

    lodging = search_places_for_queries(
        session=session,
        queries=[f"hotels in {profile.destination} {profile.stay_needs}".strip()],
        max_results=5,
        place_type="住宿",
        language=profile.language,
    )
    top_lodging = top_places(lodging, limit=4)  # 先挑出住宿候選前幾名
    for index, place in enumerate(top_lodging):
        summary = build_web_summary(f"{place['name']} {profile.destination} hotel location review", session)
        top_lodging[index] = enrich_reason(place, summary)  # 補上選中原因
        top_lodging[index]["estimatedNightlyCost"] = 3600 + index * 700  # 補估算房價
    return top_lodging


def run_attraction_agent(profile: PlanningProfile, session: SearchSession) -> List[Place]:
    """Collect a wider attraction pool so later clustering can avoid jumpy day plans."""

    queries = scoped_queries(profile.destination, profile.must_visit, f"top attractions in {profile.destination}")  # 先保留必去關鍵字
    for extra_query in [f"hidden gems in {profile.destination}", f"scenic walks in {profile.destination}"]:
        if extra_query not in queries:
            queries.append(extra_query)
    attractions = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile.trip_days + 4, 6),
        place_type="景點",
        language=profile.language,
    )
    top_attractions = top_places(attractions, limit=max(profile.trip_days * 2, 4), required_terms=profile.must_visit)  # 多天行程需要更多景點
    for index, place in enumerate(top_attractions):
        summary = build_web_summary(f"{place['name']} {profile.destination} best time to visit", session)
        top_attractions[index] = enrich_reason(place, summary)
    return top_attractions


def run_food_agent(profile: PlanningProfile, session: SearchSession) -> List[Place]:
    """Collect nearby dining options that can be attached to each attraction cluster."""

    queries = scoped_queries(profile.destination, profile.must_eat, f"best restaurants in {profile.destination}")  # 先保留必吃關鍵字
    for extra_query in [f"local favorite restaurants in {profile.destination}", f"{profile.destination} casual dinner"]:
        if extra_query not in queries:
            queries.append(extra_query)
    foods = search_places_for_queries(
        session=session,
        queries=queries,
        max_results=max(profile.trip_days + 4, 6),
        place_type="餐廳",
        language=profile.language,
    )
    top_foods = top_places(foods, limit=max(profile.trip_days + 1, 4), required_terms=profile.must_eat)  # 餐廳數量至少夠每天安排
    for index, place in enumerate(top_foods):
        summary = build_web_summary(f"{place['name']} {profile.destination} menu highlight", session)
        top_foods[index] = enrich_reason(place, summary)  # 補上選中原因
        top_foods[index]["estimatedCost"] = 450 + index * 80  # 補估算餐費
        top_foods[index]["signatureDish"] = place.get("reviewSummary") or "店家未提供清楚的招牌餐點摘要"
    return top_foods


def run_transport_agent(
    session: SearchSession,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    profile: PlanningProfile,
) -> tuple[dict, List[dict]]:
    """Build the transport comparison card shown above the itinerary output."""

    # Transport analysis is separate so the UI can explain route tradeoffs explicitly.
    rows = build_transport_modes(session=session, origin=lodging_candidates[0], destination=attraction_candidates[0])  # 住宿到代表景點的交通比較
    long_route_count = sum(1 for row in rows if row["durationMinutes"] > 60)  # 粗略判斷是否存在長距離移動
    report = {
        "agent": "transport_agent",
        "focus": f"檢查 {profile.transport_needs or '一般移動需求'} 的交通銜接與估時。",
        "candidateCount": len(rows),
        "selected": [row["name"] for row in rows],
        "rejectedSummary": (
            "部分交通方式時間過長，因此後續驗證會優先避開跨區跳點。"
            if long_route_count
            else "主要交通方式皆可行，後續將以總移動時間最短為主。"
        ),
    }
    return report, rows


def run_coordinator_agent(
    profile: PlanningProfile,
    session: SearchSession,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
) -> tuple[dict, List[Place], List[Place], List[Place], List[dict]]:
    """Combine domain-specific candidates into a validator-backed multi-day itinerary."""

    # The coordinator is where the specialized pools become one consistent end-to-end trip.
    chosen_lodging = choose_multi_lodging(lodging_candidates, attraction_candidates)  # 挑出最適合當基地的住宿
    chosen_attractions = choose_multi_attractions(profile, chosen_lodging[0], attraction_candidates)  # 依住宿位置挑景點鏈
    chosen_foods = choose_multi_foods(chosen_attractions, food_candidates, profile.trip_days)  # 為景點鏈配餐廳
    days = build_itinerary_days(
        profile=profile,
        lodging=chosen_lodging[0],
        attractions=chosen_attractions,
        foods=chosen_foods,
        session=session,
    )
    report = {
        "agent": "coordinator_agent",
        "focus": "整合住宿、景點、餐廳與驗證結果，輸出較連貫的多日路線。",
        "candidateCount": len(chosen_lodging) + len(chosen_attractions) + len(chosen_foods),
        "selected": [chosen_lodging[0]["name"], chosen_attractions[0]["name"], chosen_foods[0]["name"]],
        "rejectedSummary": "優先排除跨區跳點、重複景點，以及需要不合理交通 fallback 的候選。",
    }
    return report, chosen_lodging, chosen_attractions, chosen_foods, days


def build_agent_report(agent: str, focus: str, candidates: List[Place]) -> dict:
    """Summarize what each planning stage kept and discarded for UI transparency."""

    selected = [item["name"] for item in candidates[:3]]  # 前三個當代表選中項
    rejected_count = max(len(candidates) - len(selected), 0)  # 其餘視為未採用候選
    return {
        "agent": agent,
        "focus": focus,
        "candidateCount": len(candidates),
        "selected": selected,
        "rejectedSummary": f"共有 {rejected_count} 個候選未進入最終行程，主因是距離、評分或重複度不理想。",
    }


def build_overview(
    *,
    profile: PlanningProfile,
    mode: str,
    lodging: Place,
    attractions: List[Place],
    foods: List[Place],
) -> dict:
    """Build the summary card shown at the top of each planner response."""

    headline = "單路徑旅遊規劃" if mode == "single" else "多階段旅遊規劃"
    summary = (
        f"從 {profile.origin} 前往 {profile.destination} 的 {profile.trip_days} 天旅程，"
        f"以 {lodging['name']} 為住宿核心，串接 {attractions[0]['name']} 等景點與 {foods[0]['name']} 等餐飲候選。"
    )
    highlights = [
        f"住宿核心：{lodging.get('reasonSelected') or lodging['name']}",
        f"景點候選：共整理 {len(attractions)} 個，優先保留高評分且動線集中的地點。",
        f"餐飲候選：共整理 {len(foods)} 個，優先選擇與同日景點相近的店家。",
    ]
    return {
        "headline": headline,
        "summary": summary,
        "travelWindow": profile.travel_dates or "未指定",
        "style": profile.travel_style or "未指定",
        "budget": profile.budget,
        "highlights": highlights,
        "companions": profile.companions,
        "pacePreference": profile.pace_preference,
    }


def as_food_item(place: Place) -> dict:
    """Normalize a restaurant candidate for frontend rendering."""

    return {
        "name": place["name"],
        "category": place.get("category", "餐廳"),
        "signatureDish": place.get("signatureDish") or place.get("reviewSummary") or "暫無招牌餐點摘要",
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
    """Normalize a lodging candidate for frontend rendering."""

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
    """Keep a compact evidence snapshot so the UI can explain why a place was chosen."""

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
    """Generate the follow-up checklist shown under each plan."""

    checklist = [
        {"title": "將核心景點加入地圖清單", "status": "pending", "group": "路線"},
        {"title": "確認住宿與主要景點間的交通時間", "status": "pending", "group": "住宿"},
        {"title": "確認熱門餐廳是否需要提前訂位", "status": "pending", "group": "餐飲"},
    ]
    if profile.must_visit:
        checklist.append(
            {
                "title": f"確認必去景點是否需要預約：{profile.must_visit[0]}",
                "status": "pending",
                "group": "景點",
            }
        )
    if plan_type == "multi":
        checklist.append(
            {
                "title": "檢查多階段規劃是否仍有跨區跳點警告",
                "status": "pending",
                "group": "驗證",
            }
        )
    return checklist


def build_plan_payload(
    *,
    mode: str,
    profile: PlanningProfile,
    lodging_candidates: List[Place],
    attraction_candidates: List[Place],
    food_candidates: List[Place],
    transport_rows: List[dict],
    days: List[dict],
    agent_reports: List[dict],
) -> dict:
    """Assemble the response payload expected by the current frontend."""

    # Keep payload assembly in one place so both planner modes stay schema-compatible.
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
        ),
        "transportComparison": transport_rows,
        "lodging": [as_lodging_item(place) for place in lodging_candidates[:3]],
        "days": days,
        "foodMap": [as_food_item(place) for place in foods],
        "checklist": build_checklist(profile, mode),
        "agentReports": agent_reports,
        "sourceEvidence": {
            "lodging": [minimal_evidence(place) for place in lodging_candidates[:5]],
            "attractions": [minimal_evidence(place) for place in attraction_candidates[:8]],
            "food": [minimal_evidence(place) for place in food_candidates[:6]],
        },
    }
