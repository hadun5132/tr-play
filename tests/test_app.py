import unittest  # 內建測試框架
from unittest.mock import patch  # 把真正 planner 換成假資料

from fastapi.testclient import TestClient  # 模擬呼叫 FastAPI API

from app import app  # 被測的 FastAPI 應用


class AppIntegrationTests(unittest.TestCase):
    def test_plan_endpoint_keeps_response_shape(self):
        # Mock both planners so this test only checks API contract stability.
        mock_plan = {
            "overview": {"budget": 1000},
            "days": [{"dateLabel": "Day 1", "focus": "A", "items": []}],
            "transportComparison": [],
            "sourceEvidence": {"lodging": [], "attractions": [], "food": []},
        }
        mock_meta = {"queriedAt": "2026-01-01T00:00:00Z", "sourcesUsed": [], "providerStatus": {}, "errors": []}
        client = TestClient(app)

        with patch("app.generate_single_plan", return_value=(mock_plan, mock_meta)), patch(
            "app.generate_multi_plan", return_value=(mock_plan, mock_meta)
        ):
            response = client.post(
                "/api/plan",
                json={"origin": "Taipei", "destination": "Kyoto", "tripDays": 2, "budget": 5000},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("singlePlan", payload)
        self.assertIn("multiPlan", payload)
        self.assertIn("comparisonSummary", payload)
        self.assertIn("searchMeta", payload)


if __name__ == "__main__":
    unittest.main()
