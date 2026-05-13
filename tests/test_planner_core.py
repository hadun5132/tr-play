import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from search_providers import ProviderFailure
from travel_planner import SearchSession, build_request_profile
from travel_planner.itinerary_builder import build_itinerary_days, build_transport_modes
from travel_planner.itinerary_validator import validate_itinerary_days
from travel_planner.place_selection import (
    build_default_strategy,
    choose_multi_lodging,
    dedupe_places,
    scoped_queries,
    search_places_for_queries,
)
from travel_planner.planner_service import (
    build_route_minutes_lookup,
    run_coordinator_agent,
    run_intercity_transport_agent,
    run_strategy_agent,
    single_agent_plan,
)


class DummyRoutes:
    def compute_route(self, *, origin, destination, travel_mode):
        distance = int((abs(origin["latitude"] - destination["latitude"]) + abs(origin["longitude"] - destination["longitude"])) * 100000)
        if travel_mode == "WALK" and distance > 6000:
            raise ProviderFailure("google_routes", "no_results", "walk route unavailable")
        return {
            "source": "google_routes",
            "durationMinutes": max(distance // 1200, 12) if travel_mode != "WALK" else max(distance // 800, 10),
            "distanceMeters": distance or 1500,
            "warnings": [],
            "summary": "route ok",
            "modeLabel": {"TRANSIT": "Transit", "DRIVE": "Drive", "WALK": "Walk"}[travel_mode],
        }


class FailingIntercityRoutes(DummyRoutes):
    def compute_route(self, *, origin, destination, travel_mode):
        if travel_mode in {"TRANSIT", "DRIVE", "WALK"}:
            raise ProviderFailure("google_routes", "no_results", "no route results")
        return super().compute_route(origin=origin, destination=destination, travel_mode=travel_mode)


class DummyWeb:
    def search(self, query, max_results=3):
        return [{"title": query, "url": "https://example.com", "snippet": "summary"}]


class DummyMaps:
    def search_places(self, *, query, max_results=5, language="zh-TW"):
        base = query.lower()
        if "transport anchor" in base:
            return []
        offset = (sum(ord(char) for char in base) % 10) / 10
        return [
            sample_place(
                f"{base}-{index}",
                f"{query} #{index}",
                25.0 + offset + index * 0.01,
                121.5 + offset + index * 0.01,
            )
            for index in range(max_results)
        ]


class PartialMaps(DummyMaps):
    def search_places(self, *, query, max_results=5, language="zh-TW"):
        if "station" in query.lower():
            raise ProviderFailure("google_places", "no_results", "no station results")
        return super().search_places(query=query, max_results=max_results, language=language)


class DummyLLM:
    enabled = True

    def plan_strategy(self, profile_payload):
        return {
            "searchTopics": ["compact route planning", "station-centered itinerary"],
            "excludeTerms": ["luxury"],
            "transportStrategy": "Prefer trains and transit-first routing.",
            "lodgingAreaHint": profile_payload["destination"],
            "searchKeywords": {
                "lodging": [f"{profile_payload['destination']} hotels near station"],
                "attractions": [f"{profile_payload['destination']} scenic spots"],
                "food": [f"{profile_payload['destination']} local food"],
                "transport": [f"{profile_payload['origin']} to {profile_payload['destination']} train"],
            },
            "reasoning": "Use rail and cluster stops tightly.",
        }


class FailingLLM:
    enabled = True

    def plan_strategy(self, profile_payload):
        raise ProviderFailure("openai_strategy", "provider_error", "boom")


class DummyRegistry:
    def __init__(self, llm=None):
        self.web = DummyWeb()
        self.maps = DummyMaps()
        self.routes = DummyRoutes()
        self.llm = llm


class DummyFallbackRegistry(DummyRegistry):
    def __init__(self, llm=None):
        super().__init__(llm=llm)
        self.routes = FailingIntercityRoutes()


class DummyPartialMapsRegistry(DummyRegistry):
    def __init__(self, llm=None):
        super().__init__(llm=llm)
        self.maps = PartialMaps()


def sample_place(place_id, name, latitude=25.0, longitude=121.5, category="attraction"):
    return {
        "placeId": place_id,
        "name": name,
        "address": "Taipei",
        "rating": 4.6,
        "source": "google_places",
        "sourceUrl": "https://maps.google.com",
        "location": {"latitude": latitude, "longitude": longitude},
        "category": category,
        "reviewSummary": "nice place",
        "reasonSelected": "good fit",
        "signatureDish": "signature",
    }


class PlannerCoreTests(unittest.TestCase):
    def test_build_request_profile_uses_structured_fields(self):
        profile = build_request_profile(
            {
                "origin": "Taipei",
                "destination": "Kyoto",
                "tripDays": 4,
                "travelDates": "2026-07-12～2026-07-15",
                "mustVisit": "Temple、Bamboo/Shrine",
                "mustEat": "Ramen，Dessert",
                "adultCount": 2,
                "childCount": 1,
                "companionNote": "family trip",
            }
        )
        self.assertEqual(profile.must_visit, ["Temple", "Bamboo", "Shrine"])
        self.assertEqual(profile.must_eat, ["Ramen", "Dessert"])
        self.assertIn("2 位大人", profile.companions)
        self.assertIn("1 位小孩", profile.companions)

    def test_run_intercity_transport_agent_sets_first_and_last_day_windows(self):
        session = SearchSession("multi", DummyRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Hualien", "tripDays": 3})
        transport = run_intercity_transport_agent(profile, session)
        self.assertIn("intercity", session.notes)
        self.assertIn("firstDayAvailableStartTime", transport)
        self.assertIn("lastDayLatestDepartureTime", transport)
        self.assertIn("recommendedMode", transport)
        self.assertNotIn("estimatedRoundTripCost", transport)

    def test_run_intercity_transport_agent_falls_back_to_flight_placeholder_when_routes_fail(self):
        session = SearchSession("multi", DummyFallbackRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Tokyo", "tripDays": 3})
        transport = run_intercity_transport_agent(profile, session)
        self.assertEqual(transport["recommendedMode"], "flight_provider_required")
        self.assertTrue(transport["unresolved"])
        self.assertIn("arrivalAnchor", transport)

    def test_strategy_agent_uses_llm_when_available(self):
        session = SearchSession("multi", DummyRegistry(llm=DummyLLM()))
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 3})
        strategy = run_strategy_agent(profile, session)
        self.assertTrue(strategy.used_llm)
        self.assertFalse(strategy.fallback_triggered)
        self.assertIn("luxury", strategy.exclude_terms)

    def test_strategy_agent_falls_back_when_llm_fails(self):
        session = SearchSession("multi", DummyRegistry(llm=FailingLLM()))
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 3})
        strategy = run_strategy_agent(profile, session)
        self.assertFalse(strategy.used_llm)
        self.assertTrue(strategy.fallback_triggered)

    def test_build_itinerary_days_uses_dynamic_timing(self):
        session = SearchSession("single", DummyRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 2})
        lodging = sample_place("hotel", "Hotel", 25.0, 121.5, "lodging")
        attractions = [
            sample_place("a1", "Temple", 25.001, 121.500),
            sample_place("a2", "Garden", 25.003, 121.502),
            sample_place("a3", "Museum", 25.040, 121.540),
            sample_place("a4", "Market", 25.042, 121.541),
        ]
        foods = [
            sample_place("f1", "Ramen", 25.004, 121.503, "food"),
            sample_place("f2", "Cafe", 25.043, 121.542, "food"),
        ]
        days = build_itinerary_days(
            profile=profile,
            lodging=lodging,
            attractions=attractions,
            foods=foods,
            session=session,
            first_day_start_time="11:00",
            last_day_end_time="15:00",
        )
        first_day = days[0]
        self.assertEqual(first_day["availableStartTime"], "11:00")
        self.assertNotIn("plannedSpend", first_day)
        self.assertIn("arriveTime", first_day["items"][0])
        self.assertNotEqual(first_day["items"][0]["arriveTime"], first_day["items"][0]["leaveTime"])
        self.assertGreater(first_day["totalTravelMinutes"], 0)

    def test_build_itinerary_days_skips_unreasonably_long_attractions(self):
        session = SearchSession("single", DummyRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 1})
        lodging = sample_place("hotel", "Hotel", 25.0, 121.5, "lodging")
        attractions = [
            sample_place("near", "Nearby Temple", 25.001, 121.501),
            sample_place("far", "Far Museum", 26.2, 121.5),
        ]
        foods = [sample_place("food-1", "Ramen", 25.002, 121.502, "food")]
        days = build_itinerary_days(
            profile=profile,
            lodging=lodging,
            attractions=attractions,
            foods=foods,
            session=session,
        )
        titles = [item["title"] for item in days[0]["items"]]
        self.assertIn("Nearby Temple", titles)
        self.assertNotIn("Far Museum", titles)
        self.assertNotIn("long_segment", {issue["code"] for issue in days[0]["validationIssues"]})

    def test_validator_flags_time_and_return_window_problems(self):
        days = [
            {
                "dateLabel": "第 1 天",
                "plannedEndTime": "22:10",
                "availableEndTime": "21:00",
                "items": [
                    {
                        "title": "Late stop",
                        "placeId": "a1",
                        "travelMinutes": 35,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "WALK",
                        "distanceFromBaseMeters": 19000,
                        "segmentType": "food",
                        "travelFromPrevious": {"distanceMeters": 4000},
                    }
                ],
            }
        ]
        issues = validate_itinerary_days(days)
        codes = {issue.code for issue in issues}
        self.assertIn("return_transport_not_reserved", codes)
        self.assertIn("day_too_long", codes)
        self.assertIn("transport_fallback", codes)
        self.assertIn("meal_too_far", codes)
        self.assertIn("day_too_scattered", codes)

    def test_validator_ignores_return_to_lodging_for_duplicate_detection(self):
        days = [
            {
                "dateLabel": "第 1 天",
                "plannedEndTime": "19:00",
                "availableEndTime": "21:00",
                "items": [
                    {
                        "title": "Museum",
                        "placeId": "a1",
                        "travelMinutes": 20,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "TRANSIT",
                        "distanceFromBaseMeters": 1200,
                        "segmentType": "attraction",
                        "travelFromPrevious": {"distanceMeters": 1200},
                    },
                    {
                        "title": "返回住宿：Hotel",
                        "placeId": "hotel-1",
                        "travelMinutes": 18,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "TRANSIT",
                        "distanceFromBaseMeters": 0,
                        "segmentType": "transport",
                        "travelFromPrevious": {"distanceMeters": 1200},
                    },
                ],
            },
            {
                "dateLabel": "第 2 天",
                "plannedEndTime": "19:00",
                "availableEndTime": "21:00",
                "items": [
                    {
                        "title": "Park",
                        "placeId": "a2",
                        "travelMinutes": 20,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "TRANSIT",
                        "distanceFromBaseMeters": 1200,
                        "segmentType": "attraction",
                        "travelFromPrevious": {"distanceMeters": 1200},
                    },
                    {
                        "title": "返回住宿：Hotel",
                        "placeId": "hotel-1",
                        "travelMinutes": 18,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "TRANSIT",
                        "distanceFromBaseMeters": 0,
                        "segmentType": "transport",
                        "travelFromPrevious": {"distanceMeters": 1200},
                    },
                ],
            },
        ]
        issues = validate_itinerary_days(days)
        self.assertNotIn("duplicate_place", {issue.code for issue in issues})

    def test_choose_multi_lodging_prefers_better_route_anchor_over_raw_order(self):
        far_lodging = sample_place("l1", "Far Hotel", 25.0, 121.5, "lodging")
        near_lodging = sample_place("l2", "Near Hotel", 24.0, 121.6, "lodging")
        attraction = sample_place("a1", "Scenic Spot", 24.001, 121.601)
        chosen = choose_multi_lodging(
            [far_lodging, near_lodging],
            [attraction],
            route_time_lookup={
                ("l1", "a1"): 120,
                ("l2", "a1"): 8,
            },
        )
        self.assertEqual(chosen[0]["name"], "Near Hotel")

    def test_run_intercity_transport_agent_falls_back_when_google_routes_has_no_cross_city_path(self):
        session = SearchSession("multi", DummyFallbackRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Tokyo", "tripDays": 3})
        transport = run_intercity_transport_agent(profile, session)
        self.assertEqual(transport["recommendedMode"], "flight_provider_required")
        self.assertTrue(transport["unresolved"])
        self.assertIn("departureAnchor", transport)
        self.assertIn("arrivalAnchor", transport)
        self.assertNotIn("estimatedRoundTripCost", transport)

    def test_build_transport_modes_marks_unavailable_rows_instead_of_raising(self):
        session = SearchSession("multi", DummyFallbackRegistry())
        origin = sample_place("o1", "Origin", 25.0, 121.5, "lodging")
        destination = sample_place("d1", "Destination", 35.0, 139.7)
        rows = build_transport_modes(session=session, origin=origin, destination=destination)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["availability"] == "unavailable" for row in rows))
        self.assertTrue(all("cost" not in row for row in rows))

    def test_build_route_minutes_lookup_uses_penalty_when_route_is_unavailable(self):
        session = SearchSession("multi", DummyFallbackRegistry())
        origins = [sample_place("o1", "Origin", 25.0, 121.5, "lodging")]
        destinations = [sample_place("d1", "Destination", 35.0, 139.7)]
        lookup = build_route_minutes_lookup(session, origins, destinations, "TRANSIT")
        self.assertEqual(lookup[("o1", "d1")], 9999)

    def test_scoped_queries_keeps_city_terms_and_generic_fallback(self):
        queries = scoped_queries("Kyoto", ["ramen"], "best restaurants in Kyoto", ["station area"])
        self.assertEqual(queries[0], "Kyoto ramen")
        self.assertIn("Kyoto station area", queries)
        self.assertIn("best restaurants in Kyoto", queries)

    def test_search_places_for_queries_continues_after_no_results_query(self):
        session = SearchSession("single", DummyPartialMapsRegistry())
        places = search_places_for_queries(
            session=session,
            queries=["Tokyo station", "Tokyo"],
            max_results=2,
            place_type="transport anchor",
            language="zh-TW",
        )
        self.assertEqual(len(places), 2)
        self.assertEqual(session.to_meta()["providerStatus"]["google_places"]["status"], "ok")

    def test_dedupe_places_collapses_similar_candidates(self):
        first = sample_place("", "Kiyomizu Temple", 35.0, 135.0)
        second = sample_place("", "KiyomizuTemple", 35.0002, 135.0002)
        deduped = dedupe_places([first, second])
        self.assertEqual(len(deduped), 1)

    def test_coordinator_reports_revisions_and_returns_days(self):
        session = SearchSession("multi", DummyRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 2})
        strategy = build_default_strategy(profile)
        intercity = {
            "firstDayAvailableStartTime": "11:00",
            "lastDayLatestDepartureTime": "15:00",
        }
        lodging = [sample_place("l1", "Hotel", 25.0, 121.5, "lodging")]
        attractions = [
            sample_place("a1", "Temple", 25.001, 121.500),
            sample_place("a2", "Garden", 25.002, 121.501),
            sample_place("a3", "Museum", 25.050, 121.550),
            sample_place("a4", "Market", 25.052, 121.551),
        ]
        foods = [
            sample_place("f1", "Ramen", 25.003, 121.502, "food"),
            sample_place("f2", "Cafe", 25.053, 121.552, "food"),
        ]
        transport_report = {"warnings": ["距離住宿基地偏遠。"], "routeChecks": []}
        report, chosen_lodging, chosen_attractions, chosen_foods, days = run_coordinator_agent(
            profile=profile,
            session=session,
            strategy=strategy,
            intercity_transport=intercity,
            lodging_candidates=lodging,
            attraction_candidates=attractions,
            food_candidates=foods,
            transport_report=transport_report,
        )
        self.assertEqual(chosen_lodging[0]["name"], "Hotel")
        self.assertTrue(report["revisions"])
        self.assertTrue(days)
        self.assertTrue(chosen_attractions)
        self.assertTrue(chosen_foods)

    def test_single_agent_plan_writes_trace_file_for_review(self):
        with TemporaryDirectory() as temp_dir:
            original_trace_dir = os.environ.get("TRAVEL_PLANNER_TRACE_DIR")
            os.environ["TRAVEL_PLANNER_TRACE_DIR"] = temp_dir
            try:
                plan, meta = single_agent_plan(
                    {"origin": "Taipei", "destination": "Kyoto", "tripDays": 2},
                    DummyRegistry(),
                )
            finally:
                if original_trace_dir is None:
                    os.environ.pop("TRAVEL_PLANNER_TRACE_DIR", None)
                else:
                    os.environ["TRAVEL_PLANNER_TRACE_DIR"] = original_trace_dir

            trace_file = Path(meta["traceFile"])
            self.assertTrue(trace_file.exists())
            events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events[0]["step"], "session_started")
            self.assertEqual(events[-1]["step"], "session_finished")
            self.assertTrue(any(event["step"] == "provider_summary" for event in events))
            self.assertIn("profile_built", {event["step"] for event in events})
            self.assertEqual(meta["runId"], events[0]["runId"])
            self.assertTrue(all(event["traceSchemaVersion"] == "3" for event in events))
            self.assertEqual(plan["overview"]["headline"], "推薦方案")
            self.assertIn("planRationale", plan)
            self.assertNotIn("decisionTraceId", meta)


if __name__ == "__main__":
    unittest.main()
