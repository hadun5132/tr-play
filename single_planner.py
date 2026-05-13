"""Wrapper for the single-planner execution path."""

from typing import Optional

from search_providers import ProviderFailure, ProviderRegistry
from travel_planner import PlanningFailure, single_agent_plan


def generate_single_plan(request_data: dict, registry: Optional[ProviderRegistry] = None) -> tuple[dict, dict]:
    """Build providers from environment settings, then execute the single-path planner."""

    try:
        active_registry = registry or ProviderRegistry.from_env()
    except ProviderFailure as failure:
        raise PlanningFailure(failure.code, failure.message, search_meta={}, status_code=503) from failure
    return single_agent_plan(request_data, active_registry)
