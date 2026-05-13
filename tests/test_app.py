import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app


class AppIntegrationTests(unittest.TestCase):
    def test_plan_endpoint_keeps_response_shape_with_new_fields(self):
        mock_plan = {
            "overview": {"budget": 1000, "headline": "AI Recommended Plan"},
            "intercityTransport": {"recommendedMode": "Transit", "estimatedRoundTripCost": 900},
            "budgetPlan": {"dailyFlexibleBudget": 250},
            "days": [{"dateLabel": "Day 1", "focus": "A", "items": [], "categorySpend": {}}],
            "transportComparison": [],
            "sourceEvidence": {"lodging": [], "attractions": [], "food": []},
            "agentReports": [],
            "planRationale": ["reason"],
            "unresolvedItems": [],
            "flightSegments": [],
            "feasibilityChecks": {"passed": True},
        }
        mock_meta = {
            "queriedAt": "2026-01-01T00:00:00Z",
            "sourcesUsed": [],
            "providerStatus": {},
            "errors": [],
            "llmUsed": False,
            "strategyPromptVersion": "strategy-v1",
            "fallbackTriggered": True,
            "planningLogSummary": ["summary"],
            "decisionTraceId": "trace-1",
            "discussionRounds": [],
            "repairApplied": False,
            "evidenceStats": {},
            "apiStatusSummary": {},
        }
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
        self.assertIn("intercityTransport", payload["singlePlan"])
        self.assertIn("budgetPlan", payload["singlePlan"])
        self.assertIn("llmUsed", payload["searchMeta"])
        self.assertIn("planRationale", payload["singlePlan"])
        self.assertIn("decisionTraceId", payload["searchMeta"])


if __name__ == "__main__":
    unittest.main()
