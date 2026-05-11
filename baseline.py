from planner_core import PlanningFailure, single_agent_plan
from search_providers import ProviderFailure, ProviderRegistry


def generate_single_plan(request_data: dict) -> tuple[dict, dict]:
    try:
        registry = ProviderRegistry.from_env()
    except ProviderFailure as failure:
        raise PlanningFailure(failure.code, failure.message, search_meta={}, status_code=503) from failure
    return single_agent_plan(request_data, registry)
