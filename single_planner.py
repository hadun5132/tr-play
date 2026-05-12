"""Wrapper for the single-planner execution path."""  # 單 agent 規劃的薄包裝入口

from travel_planner import PlanningFailure, single_agent_plan  # 核心規劃邏輯與對外錯誤型別
from search_providers import ProviderFailure, ProviderRegistry  # 外部搜尋 provider 工廠


def generate_single_plan(request_data: dict) -> tuple[dict, dict]:
    """Build providers from environment settings, then execute the single-path planner."""

    try:
        registry = ProviderRegistry.from_env()  # 從環境變數建立搜尋/地圖/路線 provider
    except ProviderFailure as failure:
        raise PlanningFailure(failure.code, failure.message, search_meta={}, status_code=503) from failure  # 統一轉成 API 可處理的錯誤
    return single_agent_plan(request_data, registry)  # 交給真正的單 agent 流程
