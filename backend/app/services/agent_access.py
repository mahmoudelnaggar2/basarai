"""The User's switch that stops all their Agents at once (ADR-0003)."""

from app.core.supabase import get_service_client


def is_agent_access_enabled(user_id: str) -> bool:
    """Read the switch, never from a cache. Raises if it can't be read."""
    result = (
        get_service_client()
        .table("profiles")
        .select("agent_access_enabled")
        .eq("user_id", user_id)
        .execute()
    )
    return _switch_in(result.data)


def set_agent_access(user_id: str, enabled: bool) -> bool:
    """Save the switch and return what was saved. Raises if nothing was."""
    result = (
        get_service_client()
        .table("profiles")
        .update({"agent_access_enabled": enabled})
        .eq("user_id", user_id)
        .execute()
    )
    return _switch_in(result.data)


def _switch_in(rows: list[dict]) -> bool:
    [row] = rows
    enabled = row["agent_access_enabled"]
    if not isinstance(enabled, bool):
        raise TypeError("agent_access_enabled is not true or false")
    return enabled
