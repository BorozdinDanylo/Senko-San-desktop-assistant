import httpx2
from openai import DefaultAsyncHttpxClient


def ipv4_client() -> DefaultAsyncHttpxClient:
    """Bind OpenAI connections to IPv4 on hosts with unreliable IPv6 routing."""
    transport: httpx2.AsyncHTTPTransport = httpx2.AsyncHTTPTransport(local_address="0.0.0.0")
    return DefaultAsyncHttpxClient(transport=transport)
