# Клієнт HTTP для запитів до OpenAI використовує IPv4.

import httpx2
from core import meter
from openai import DefaultAsyncHttpxClient


def ipv4_client() -> DefaultAsyncHttpxClient:
    """Bind OpenAI connections to IPv4 on hosts with unreliable IPv6 routing."""
    transport: httpx2.AsyncHTTPTransport = httpx2.AsyncHTTPTransport(
        local_address="0.0.0.0"
    )
    return DefaultAsyncHttpxClient(
        transport=transport, event_hooks={"request": [meter.on_request]}
    )
