import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app


class AppIntegrationTests(unittest.TestCase):
    def test_plan_endpoint_keeps_response_shape_with_new_fields(self):
        mock_plan = {
            "overview": {"headline": "AI 推薦方案"},
            "intercityTransport": {"recommendedMode": "大眾運輸"},
            "days": [{"dateLabel": "第 1 天", "focus": "A", "items": []}],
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
            "repairApplied": False,
            "traceFile": "test_runs/sample.jsonl",
            "runId": "trace-1",
        }
        client = TestClient(app)

        with patch("app.generate_single_plan", return_value=(mock_plan, mock_meta)), patch(
            "app.generate_multi_plan", return_value=(mock_plan, mock_meta)
        ):
            response = client.post(
                "/api/plan",
                json={"origin": "Taipei", "destination": "Kyoto", "tripDays": 2},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("singlePlan", payload)
        self.assertIn("multiPlan", payload)
        self.assertIn("comparisonSummary", payload)
        self.assertIn("searchMeta", payload)
        self.assertIn("intercityTransport", payload["singlePlan"])
        self.assertIn("llmUsed", payload["searchMeta"])
        self.assertIn("planRationale", payload["singlePlan"])
        self.assertIn("traceFiles", payload["searchMeta"])

    def test_debug_providers_endpoint_returns_probe_payload(self):
        client = TestClient(app)
        mocked = {"ok": True, "status": 200, "message": "ok"}

        with patch("app.probe_openai", return_value=mocked), patch(
            "app.probe_serpapi", return_value=mocked
        ), patch("app.probe_google_maps", return_value=mocked):
            response = client.get("/api/debug/providers")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("providers", payload)
        self.assertEqual(payload["providers"]["openai"]["status"], 200)
        self.assertEqual(payload["providers"]["serpapi"]["status"], 200)
        self.assertEqual(payload["providers"]["googleMaps"]["status"], 200)


if __name__ == "__main__":
    unittest.main()
