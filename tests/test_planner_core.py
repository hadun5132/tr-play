import unittest  # 內建測試框架

from travel_planner import SearchSession, build_comparison_summary, build_request_profile
from travel_planner.itinerary_builder import build_itinerary_days
from travel_planner.itinerary_validator import validate_itinerary_days
from travel_planner.place_selection import build_web_summary, choose_multi_lodging, dedupe_places, scoped_queries
from travel_planner.planner_service import build_plan_payload
from search_providers import ProviderFailure


class DummyRoutes:
    def compute_route(self, *, origin, destination, travel_mode):
        # Use deterministic fake routes so itinerary logic can be tested without network calls.
        distance = abs(origin["latitude"] - destination["latitude"]) * 100000
        if travel_mode == "WALK" and distance > 3000:
            raise ProviderFailure("google_routes", "no_results", "walk route unavailable")
        return {
            "source": "google_routes",
            "durationMinutes": 20 if travel_mode != "WALK" else 15,
            "distanceMeters": int(distance) or 1500,
            "warnings": [],
            "summary": "route ok",
            "modeLabel": {"TRANSIT": "大眾運輸", "DRIVE": "開車", "WALK": "步行"}[travel_mode],
        }


class DummyProvider:
    def search(self, query, max_results=3):
        return [{"title": query, "url": "https://example.com", "snippet": "summary"}]  # 假的網頁搜尋結果


class EmptyProvider:
    def search(self, query, max_results=3):
        raise ProviderFailure("serpapi", "no_results", "no results")


class DummyMaps:
    def search_places(self, *, query, max_results=5, language="zh-TW"):
        return []  # 這支假 provider 用來測沒有地點資料時的行為


class DummyRegistry:
    def __init__(self):
        self.web = DummyProvider()  # 假網頁搜尋
        self.maps = DummyMaps()  # 假地點搜尋
        self.routes = DummyRoutes()  # 假路線搜尋


def sample_place(place_id, name, latitude=25.0, longitude=121.5, category="景點"):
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
        "estimatedNightlyCost": 4300,
        "estimatedCost": 500,
        "signatureDish": "signature",
    }


class PlannerCoreTests(unittest.TestCase):
    def test_build_request_profile_uses_structured_fields(self):
        # Verify request normalization folds frontend fields into one planning profile.
        profile = build_request_profile(
            {
                "origin": "Taipei",
                "destination": "Kyoto",
                "tripDays": 4,
                "travelDates": "2026-07-12 ~ 2026-07-15",
                "budget": 42000,
                "mustVisit": "清水寺, 嵐山",
                "mustEat": "拉麵, 甜點",
                "adultCount": 2,
                "childCount": 1,
                "companionNote": "family trip",
            }
        )
        self.assertEqual(profile.must_visit, ["清水寺", "嵐山"])
        self.assertEqual(profile.must_eat, ["拉麵", "甜點"])
        self.assertIn("2 位成人", profile.companions)
        self.assertIn("1 位孩童", profile.companions)

    def test_build_comparison_summary_uses_real_metrics(self):
        single = {
            "overview": {"budget": 40000},
            "days": [{"dateLabel": "Day 1", "focus": "A", "items": [{"evidence": "x"}]}],
            "transportComparison": [{"warnings": []}],
            "sourceEvidence": {"lodging": [{"name": "L1"}], "attractions": [], "food": []},
        }
        multi = {
            "overview": {"budget": 43000},
            "days": [
                {
                    "dateLabel": "Day 1",
                    "focus": "B",
                    "items": [{"evidence": "x"}, {"evidence": "y"}],
                    "validationIssues": [{"code": "transport_fallback"}],
                }
            ],
            "transportComparison": [{"warnings": ["long route"]}],
            "sourceEvidence": {"lodging": [{"name": "L1"}], "attractions": [{"name": "A1"}], "food": [{"name": "F1"}]},
        }
        summary = build_comparison_summary(single, multi)
        self.assertEqual(summary["budgetDiff"], 3000)
        self.assertEqual(summary["sourceCoverageDiff"], 2)
        self.assertEqual(summary["activityDensityDiff"], 1)
        self.assertEqual(summary["transportWarningDiff"], 2)

    def test_build_plan_payload_keeps_source_evidence(self):
        profile = build_request_profile(
            {"origin": "Taipei", "destination": "Kyoto", "tripDays": 3, "travelDates": "", "budget": 30000}
        )
        lodging = [sample_place("l1", "Hotel", category="住宿")]
        attractions = [sample_place("a1", "Temple"), sample_place("a2", "Bamboo"), sample_place("a3", "Market")]
        foods = [
            sample_place("f1", "Ramen", category="餐廳"),
            sample_place("f2", "Dessert", category="餐廳"),
            sample_place("f3", "Coffee", category="餐廳"),
        ]
        days = [{"dateLabel": "Day 1", "focus": "Temple", "dayBudget": 10000, "items": []}]
        payload = build_plan_payload(
            mode="multi",
            profile=profile,
            lodging_candidates=lodging,
            attraction_candidates=attractions,
            food_candidates=foods,
            transport_rows=[],
            days=days,
            agent_reports=[],
        )
        self.assertIn("sourceEvidence", payload)
        self.assertEqual(payload["sourceEvidence"]["lodging"][0]["placeId"], "l1")

    def test_build_web_summary_returns_empty_when_public_search_has_no_results(self):
        registry = DummyRegistry()
        registry.web = EmptyProvider()
        session = SearchSession("single", registry)
        summary = build_web_summary("Kyoto ramen menu highlight", session)
        self.assertEqual(summary, "")
        self.assertEqual(session.errors[0]["code"], "no_results")

    def test_choose_multi_lodging_prefers_better_route_anchor_over_raw_order(self):
        far_lodging = sample_place("l1", "Far Hotel", 25.0, 121.5, "住宿")
        near_lodging = sample_place("l2", "Near Hotel", 24.0, 121.6, "住宿")
        attraction = sample_place("a1", "Scenic Spot", 24.001, 121.601)
        chosen = choose_multi_lodging([far_lodging, near_lodging], [attraction])
        self.assertEqual(chosen[0]["name"], "Near Hotel")

    def test_scoped_queries_keeps_city_terms_and_generic_fallback(self):
        queries = scoped_queries("Kyoto", ["ramen"], "best restaurants in Kyoto")
        self.assertEqual(queries[0], "Kyoto ramen")
        self.assertIn("best restaurants in Kyoto", queries)

    def test_dedupe_places_collapses_similar_candidates(self):
        first = sample_place("", "Kiyomizu Temple", 35.0, 135.0)
        second = sample_place("", "KiyomizuTemple", 35.0002, 135.0002)
        deduped = dedupe_places([first, second])
        self.assertEqual(len(deduped), 1)

    def test_build_itinerary_days_avoids_duplicate_places_across_days(self):
        # The itinerary builder should distribute candidates instead of reusing the same stop.
        session = SearchSession("single", DummyRegistry())
        profile = build_request_profile({"origin": "Taipei", "destination": "Kyoto", "tripDays": 2, "budget": 20000})
        lodging = sample_place("hotel", "Hotel", 25.0, 121.5, "住宿")
        attractions = [
            sample_place("a1", "Temple", 25.001, 121.500),
            sample_place("a2", "Garden", 25.002, 121.501),
            sample_place("a3", "Museum", 25.050, 121.550),
            sample_place("a4", "Market", 25.051, 121.551),
        ]
        foods = [
            sample_place("f1", "Ramen", 25.003, 121.502, "餐廳"),
            sample_place("f2", "Cafe", 25.052, 121.552, "餐廳"),
        ]
        days = build_itinerary_days(profile=profile, lodging=lodging, attractions=attractions, foods=foods, session=session)
        place_ids = [item["placeId"] for day in days for item in day["items"]]
        self.assertEqual(len(place_ids), len(set(place_ids)))

    def test_validator_flags_unreasonable_transport_fallback(self):
        days = [
            {
                "items": [
                    {
                        "title": "Long Walk",
                        "placeId": "a1",
                        "travelMinutes": 35,
                        "requestedTransport": "TRANSIT",
                        "resolvedTransport": "WALK",
                        "distanceFromBaseMeters": 1000,
                    }
                ]
            }
        ]
        issues = validate_itinerary_days(days)
        self.assertTrue(any(issue.code == "transport_fallback" for issue in issues))


if __name__ == "__main__":
    unittest.main()
