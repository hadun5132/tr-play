from __future__ import annotations

"""Helpers for comparing the recommended and alternative planner outputs."""


def build_comparison_summary(single_plan: dict, multi_plan: dict) -> dict:
    single_overview = single_plan.get("overview", {})
    multi_overview = multi_plan.get("overview", {})
    single_budget_plan = single_plan.get("budgetPlan", {})
    multi_budget_plan = multi_plan.get("budgetPlan", {})
    single_lodging = (single_plan.get("lodging") or [{}])[0]
    multi_lodging = (multi_plan.get("lodging") or [{}])[0]
    single_food = (single_plan.get("foodMap") or [{}])[0]
    multi_food = (multi_plan.get("foodMap") or [{}])[0]

    daily_highlights = []
    single_days = single_plan.get("days", [])
    multi_days = multi_plan.get("days", [])
    for index in range(max(len(single_days), len(multi_days))):
        single_day = single_days[index] if index < len(single_days) else {"dateLabel": f"Day {index + 1}"}
        multi_day = multi_days[index] if index < len(multi_days) else {"dateLabel": f"Day {index + 1}"}
        daily_highlights.append(
            {
                "day": single_day.get("dateLabel") or multi_day.get("dateLabel"),
                "singleFocus": single_day.get("focus", ""),
                "multiFocus": multi_day.get("focus", ""),
                "singleStops": len(single_day.get("items", [])),
                "multiStops": len(multi_day.get("items", [])),
                "difference": describe_density_difference(single_day, multi_day),
            }
        )

    return {
        "summaryCards": [
            {"label": "Style", "value": multi_overview.get("style", "balanced"), "unit": ""},
            {
                "label": "Daily budget delta",
                "value": int(multi_budget_plan.get("dailyFlexibleBudget", 0)) - int(single_budget_plan.get("dailyFlexibleBudget", 0)),
                "unit": "",
            },
            {
                "label": "Nightly pace",
                "value": multi_overview.get("pacePreference", ""),
                "unit": "",
            },
            {
                "label": "Stop density delta",
                "value": sum(len(day.get("items", [])) for day in multi_days) - sum(len(day.get("items", [])) for day in single_days),
                "unit": "stops",
            },
        ],
        "dailyHighlights": daily_highlights,
        "keyDifferences": [
            f"Recommended plan style: {single_overview.get('style', 'balanced')}",
            f"Alternative plan style: {multi_overview.get('style', 'balanced')}",
            f"Recommended lodging base: {single_lodging.get('name', 'TBD')}",
            f"Alternative lodging base: {multi_lodging.get('name', 'TBD')}",
            f"Recommended food cue: {single_food.get('name', 'TBD')}",
            f"Alternative food cue: {multi_food.get('name', 'TBD')}",
        ],
        "prosCons": {
            "single": [
                "Keeps the strongest emotional highlights and follows the main trip brief closely.",
                "May spend more budget to preserve marquee stops and signature meals.",
            ],
            "multi": [
                "Reflects a second-pass discussion that usually smooths route friction and nightly timing.",
                "May trim some ambition in exchange for a calmer, more human rhythm.",
            ],
        },
    }


def describe_density_difference(single_day: dict, multi_day: dict) -> str:
    single_stops = len(single_day.get("items", []))
    multi_stops = len(multi_day.get("items", []))
    if multi_stops == single_stops:
        return "Similar density"
    if multi_stops > single_stops:
        return "Alternative plan is denser"
    return "Alternative plan is lighter"
