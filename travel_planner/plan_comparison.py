from __future__ import annotations

"""Helpers for comparing the recommended and alternative planner outputs."""


def build_comparison_summary(single_plan: dict, multi_plan: dict) -> dict:
    single_overview = single_plan.get("overview", {})
    multi_overview = multi_plan.get("overview", {})
    single_lodging = (single_plan.get("lodging") or [{}])[0]
    multi_lodging = (multi_plan.get("lodging") or [{}])[0]
    single_food = (single_plan.get("foodMap") or [{}])[0]
    multi_food = (multi_plan.get("foodMap") or [{}])[0]
    single_days = single_plan.get("days", [])
    multi_days = multi_plan.get("days", [])

    daily_highlights = []
    for index in range(max(len(single_days), len(multi_days))):
        single_day = single_days[index] if index < len(single_days) else {"dateLabel": f"第 {index + 1} 天"}
        multi_day = multi_days[index] if index < len(multi_days) else {"dateLabel": f"第 {index + 1} 天"}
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
            {"label": "備選方案風格", "value": multi_overview.get("style", "平衡"), "unit": ""},
            {"label": "備選方案節奏", "value": multi_overview.get("pacePreference", "平衡"), "unit": ""},
            {
                "label": "停點數差異",
                "value": sum(len(day.get("items", [])) for day in multi_days) - sum(len(day.get("items", [])) for day in single_days),
                "unit": "站",
            },
            {
                "label": "移動時間差異",
                "value": sum(int(day.get("totalTravelMinutes") or 0) for day in multi_days)
                - sum(int(day.get("totalTravelMinutes") or 0) for day in single_days),
                "unit": "分鐘",
            },
        ],
        "dailyHighlights": daily_highlights,
        "keyDifferences": [
            f"推薦方案風格：{single_overview.get('style', '平衡')}",
            f"備選方案風格：{multi_overview.get('style', '平衡')}",
            f"推薦住宿基地：{single_lodging.get('name', '未提供')}",
            f"備選住宿基地：{multi_lodging.get('name', '未提供')}",
            f"推薦美食重點：{single_food.get('name', '未提供')}",
            f"備選美食重點：{multi_food.get('name', '未提供')}",
        ],
        "prosCons": {
            "single": [
                "推薦方案通常會保留較完整的代表性景點與主要動線。",
                "如果你想多看一些點，推薦方案通常會比較有效率。",
            ],
            "multi": [
                "備選方案通常會更重視早點回住宿、減少繞路與疲勞。",
                "如果你想走得更順、更鬆，備選方案通常會比較適合。",
            ],
        },
    }


def describe_density_difference(single_day: dict, multi_day: dict) -> str:
    single_stops = len(single_day.get("items", []))
    multi_stops = len(multi_day.get("items", []))
    if multi_stops == single_stops:
        return "兩個方案這一天的停點密度接近。"
    if multi_stops > single_stops:
        return "備選方案這一天安排得更滿。"
    return "備選方案這一天安排得更鬆。"
