"""The one Supabase client that every request and Agent tool shares."""

import httpx

from app.core.supabase import get_service_client


def test_the_shared_client_is_safe_to_use_from_many_threads():
    """httpx breaks when threads share an HTTP/2 connection, Supabase's default."""
    get_service_client.cache_clear()
    try:
        client = get_service_client()
        for session in (client.postgrest.session, client.storage.session):
            assert session._transport._pool._http2 is False
            assert session.timeout == httpx.Timeout(30)
    finally:
        get_service_client.cache_clear()
