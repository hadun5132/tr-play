"""Wrapper for the multi-stage planner execution path."""  # 多 agent 規劃的薄包裝入口

from travel_planner import PlanningFailure, multi_agent_plan  # 核心規劃邏輯與對外錯誤型別
from search_providers import ProviderFailure, ProviderRegistry  # 外部搜尋 provider 工廠


def generate_multi_plan(request_data: dict) -> tuple[dict, dict]:
    """Build providers from environment settings, then execute the multi-stage planner."""

    try:
        registry = ProviderRegistry.from_env()  # 從環境變數建立搜尋/地圖/路線 provider
    except ProviderFailure as failure:
        raise PlanningFailure(failure.code, failure.message, search_meta={}, status_code=503) from failure  # 統一轉成 API 可處理的錯誤
    return multi_agent_plan(request_data, registry)  # 交給真正的多 agent 流程
