from functools import lru_cache

import httpx
from supabase import Client, ClientOptions, create_client

from app.config import settings


@lru_cache(maxsize=1)
def get_service_client() -> Client:
    return create_client(
        settings.SUPABASE_URL,
        settings.SUPABASE_SECRET_KEY,
        options=ClientOptions(
            # Threads share this client. By default it would use HTTP/2, and
            # httpx corrupts an HTTP/2 connection that several threads use.
            httpx_client=httpx.Client(http2=False, timeout=30, follow_redirects=True)
        ),
    )
