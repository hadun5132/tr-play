"""Wrapper for the multi-stage planner execution path."""

from typing import Optional

from search_providers import ProviderFailure, ProviderRegistry
from travel_planner import PlanningFailure, multi_agent_plan


def generate_multi_plan(request_data: dict, registry: Optional[ProviderRegistry] = None) -> tuple[dict, dict]:
    """Build providers from environment settings, then execute the multi-stage planner."""

    try:
        active_registry = registry or ProviderRegistry.from_env()
    except ProviderFailure as failure:
        raise PlanningFailure(failure.code, failure.message, search_meta={}, status_code=503) from failure
    return multi_agent_plan(request_data, active_registry)
