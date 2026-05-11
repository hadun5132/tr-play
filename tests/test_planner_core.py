import unittest

from planner_core import (
    SearchSession,
    build_comparison_summary,
    build_plan_payload,
    build_request_profile,
    build_web_summary,
    choose_multi_lodging,
    scoped_queries,
)
from search_providers import ProviderFailure


class DummyRoutes:
    def compute_route(self, *, origin, destination, travel_mode):
        return {
            "source": "google_routes",
            "durationMinutes": 20,
            "distanceMeters": 4000,
            "warnings": [],
            "summary": "測試路線",
            "modeLabel": "大眾運輸",
        }


class DummyProvider:
    def search(self, query, max_results=3):
        return [{"title": query, "url": "https://example.com", "snippet": "公開摘要"}]


class EmptyProvider:
    def search(self, query, max_results=3):
        raise ProviderFailure("serpapi", "no_results", "查無結果")


class DummyMaps:
    def search_places(self, *, query, max_results=5, language="zh-TW"):
        return []


class DummyRegistry:
    def __init__(self):
        self.web = DummyProvider()
        self.maps = DummyMaps()
        self.routes = DummyRoutes()


def sample_place(place_id, name):
    return {
        "placeId": place_id,
        "name": name,
        "address": "京都市",
        "rating": 4.6,
        "source": "google_places",
        "sourceUrl": "https://maps.google.com",
        "location": {"latitude": 35.0, "longitude": 135.0},
        "category": "景點",
        "reviewSummary": "真實資料摘要",
        "reasonSelected": "真實原因",
        "estimatedNightlyCost": 4300,
        "estimatedCost": 500,
        "signatureDish": "招牌料理",
    }


class PlannerCoreTests(unittest.TestCase):
    def test_build_request_profile_uses_structured_fields(self):
        profile = build_request_profile(
            {
                "origin": "台北",
                "destination": "京都",
                "tripDays": 4,
                "travelDates": "2026-07-12 ~ 2026-07-15",
                "budget": 42000,
                "mustVisit": "清水寺, 嵐山",
                "mustEat": "拉麵, 抹茶",
                "adultCount": 2,
                "childCount": 1,
                "companionNote": "帶推車",
            }
        )
        self.assertEqual(profile["must_visit"], ["清水寺", "嵐山"])
        self.assertEqual(profile["must_eat"], ["拉麵", "抹茶"])
        self.assertIn("2 位成人", profile["companions"])
        self.assertIn("1 位孩童", profile["companions"])

    def test_build_comparison_summary_uses_real_metrics(self):
        single = {
            "overview": {"budget": 40000},
            "days": [{"dateLabel": "Day 1", "focus": "A", "items": [{"evidence": "x"}]}],
            "foodMap": [{"name": "店1"}],
            "transportComparison": [{"warnings": []}],
            "sourceEvidence": {"lodging": [{"name": "L1"}], "attractions": [], "food": []},
        }
        multi = {
            "overview": {"budget": 43000},
            "days": [{"dateLabel": "Day 1", "focus": "B", "items": [{"evidence": "x"}, {"evidence": "y"}]}],
            "foodMap": [{"name": "店1"}, {"name": "店2"}],
            "transportComparison": [{"warnings": ["long route"]}],
            "sourceEvidence": {"lodging": [{"name": "L1"}], "attractions": [{"name": "A1"}], "food": [{"name": "F1"}]},
        }
        summary = build_comparison_summary(single, multi)
        self.assertEqual(summary["budgetDiff"], 3000)
        self.assertEqual(summary["sourceCoverageDiff"], 2)
        self.assertEqual(summary["activityDensityDiff"], 1)
        self.assertEqual(summary["transportWarningDiff"], 1)

    def test_build_plan_payload_keeps_source_evidence(self):
        profile = build_request_profile(
            {
                "origin": "台北",
                "destination": "京都",
                "tripDays": 3,
                "travelDates": "",
                "budget": 30000,
            }
        )
        lodging = [sample_place("l1", "京都飯店")]
        attractions = [sample_place("a1", "清水寺"), sample_place("a2", "嵐山"), sample_place("a3", "伏見稻荷")]
        foods = [sample_place("f1", "拉麵店"), sample_place("f2", "抹茶店"), sample_place("f3", "燒肉店")]
        days = [
            {
                "dateLabel": "Day 1",
                "focus": "清水寺",
                "dayBudget": 10000,
                "items": [],
            }
        ]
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
        summary = build_web_summary("花蓮 泰式料理 menu highlight", session)
        self.assertEqual(summary, "")
        self.assertEqual(session.errors[0]["code"], "no_results")

    def test_choose_multi_lodging_prefers_better_route_anchor_over_raw_order(self):
        far_lodging = sample_place("l1", "遠飯店")
        far_lodging["location"] = {"latitude": 25.0, "longitude": 121.5}
        near_lodging = sample_place("l2", "近飯店")
        near_lodging["location"] = {"latitude": 24.0, "longitude": 121.6}
        attraction = sample_place("a1", "景點")
        attraction["location"] = {"latitude": 24.001, "longitude": 121.601}
        chosen = choose_multi_lodging([far_lodging, near_lodging], [attraction])
        self.assertEqual(chosen[0]["name"], "近飯店")

    def test_scoped_queries_keeps_city_terms_and_generic_fallback(self):
        queries = scoped_queries("花蓮", ["泰式料理"], "best restaurants in 花蓮")
        self.assertEqual(queries[0], "花蓮 泰式料理")
        self.assertIn("best restaurants in 花蓮", queries)


if __name__ == "__main__":
    unittest.main()
