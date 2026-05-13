from __future__ import annotations

"""Helpers for comparing the single and multi planner outputs."""


def build_comparison_summary(single_plan: dict, multi_plan: dict) -> dict:
    single_days = single_plan.get("days", [])
    multi_days = multi_plan.get("days", [])
    single_sources = count_evidence(single_plan)
    multi_sources = count_evidence(multi_plan)
    single_items = sum(len(day.get("items", [])) for day in single_days)
    multi_items = sum(len(day.get("items", [])) for day in multi_days)
    single_budget = single_plan.get("overview", {}).get("budget", 0)
    multi_budget = multi_plan.get("overview", {}).get("budget", 0)
    single_warnings = count_transport_warnings(single_plan)
    multi_warnings = count_transport_warnings(multi_plan)

    highlights = []
    for index in range(max(len(single_days), len(multi_days))):
        single_day = single_days[index] if index < len(single_days) else {"dateLabel": f"Day {index + 1}", "items": []}
        multi_day = multi_days[index] if index < len(multi_days) else {"dateLabel": f"Day {index + 1}", "items": []}
        highlights.append(
            {
                "day": single_day.get("dateLabel") or multi_day.get("dateLabel"),
                "singleFocus": single_day.get("focus", ""),
                "multiFocus": multi_day.get("focus", ""),
                "singleStops": len(single_day.get("items", [])),
                "multiStops": len(multi_day.get("items", [])),
                "evidenceGap": per_day_evidence(multi_day) - per_day_evidence(single_day),
            }
        )

    return {
        "sourceCoverageDiff": multi_sources - single_sources,
        "activityDensityDiff": multi_items - single_items,
        "budgetDiff": multi_budget - single_budget,
        "transportWarningDiff": multi_warnings - single_warnings,
        "dailyHighlights": highlights,
        "summaryCards": [
            {"label": "Evidence coverage", "value": multi_sources - single_sources, "unit": "items"},
            {"label": "Activity density", "value": multi_items - single_items, "unit": "stops"},
            {"label": "Budget delta", "value": multi_budget - single_budget, "unit": "currency"},
            {"label": "Warning delta", "value": multi_warnings - single_warnings, "unit": "issues"},
        ],
        "prosCons": {
            "single": [
                "Single planning is easier to explain and has fewer moving parts.",
                "Single planning is less responsive to validator and transport feedback.",
            ],
            "multi": [
                "Multi-agent planning surfaces route, budget, and repair reasoning more explicitly.",
                "Multi-agent planning can trade simplicity for better feasibility and transparency.",
            ],
        },
    }


def count_evidence(plan: dict) -> int:
    evidence = plan.get("sourceEvidence", {})
    return sum(len(items) for items in evidence.values() if isinstance(items, list))


def count_transport_warnings(plan: dict) -> int:
    total = 0
    for row in plan.get("transportComparison", []):
        total += len(row.get("warnings", []))
    for day in plan.get("days", []):
        total += len(day.get("validationIssues", []))
    for report in plan.get("agentReports", []):
        total += len(report.get("warnings", []))
    return total


def per_day_evidence(day: dict) -> int:
    return sum(1 for item in day.get("items", []) if item.get("evidence"))
