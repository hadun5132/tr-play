from __future__ import annotations

"""Helpers for comparing the single and multi planner outputs."""  # 產生 single / multi 的比較摘要

from typing import List


def build_comparison_summary(single_plan: dict, multi_plan: dict) -> dict:
    # Compute lightweight deltas so the frontend can compare the two planner strategies.
    single_days = single_plan.get("days", [])  # 單 agent 每日行程
    multi_days = multi_plan.get("days", [])  # 多 agent 每日行程
    single_sources = count_evidence(single_plan)  # 單 agent 證據覆蓋量
    multi_sources = count_evidence(multi_plan)  # 多 agent 證據覆蓋量
    single_items = sum(len(day.get("items", [])) for day in single_days)  # 單 agent 活動密度
    multi_items = sum(len(day.get("items", [])) for day in multi_days)  # 多 agent 活動密度
    single_budget = single_plan.get("overview", {}).get("budget", 0)  # 單 agent 預算
    multi_budget = multi_plan.get("overview", {}).get("budget", 0)  # 多 agent 預算
    single_warnings = count_transport_warnings(single_plan)  # 單 agent 警告數
    multi_warnings = count_transport_warnings(multi_plan)  # 多 agent 警告數

    highlights = []  # 逐日比較差異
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
                "evidenceGap": per_day_evidence(single_day) - per_day_evidence(multi_day),
            }
        )

    return {
        "sourceCoverageDiff": multi_sources - single_sources,
        "activityDensityDiff": multi_items - single_items,
        "budgetDiff": multi_budget - single_budget,
        "transportWarningDiff": multi_warnings - single_warnings,
        "dailyHighlights": highlights,
        "summaryCards": [
            {"label": "資料來源差異", "value": multi_sources - single_sources, "unit": "筆"},
            {"label": "行程密度差異", "value": multi_items - single_items, "unit": "站"},
            {"label": "預算差異", "value": multi_budget - single_budget, "unit": "元"},
            {"label": "交通警告差異", "value": multi_warnings - single_warnings, "unit": "則"},
        ],
        "prosCons": {
            "single": [
                "單一路徑輸出較穩定，適合快速回應。",
                "缺少後續驗證時，較容易出現連續多段交通成本偏高的安排。",
            ],
            "multi": [
                "多階段選點與驗證能更積極地壓低跨區跳點與重複景點。",
                "候選多、驗證多時，生成成本與路線檢查次數也會增加。",
            ],
        },
    }


def count_evidence(plan: dict) -> int:
    evidence = plan.get("sourceEvidence", {})  # 取出前端展示的證據區塊
    return sum(len(items) for items in evidence.values() if isinstance(items, list))  # 合計證據筆數


def count_transport_warnings(plan: dict) -> int:
    total = 0  # 同時計算交通 warnings 與 itinerary validator 問題數
    for row in plan.get("transportComparison", []):
        total += len(row.get("warnings", []))
    for day in plan.get("days", []):
        total += len(day.get("validationIssues", []))
    return total


def per_day_evidence(day: dict) -> int:
    return sum(1 for item in day.get("items", []) if item.get("evidence"))
