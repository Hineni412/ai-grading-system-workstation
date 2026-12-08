"""HTTP helpers for the application's loopback endpoints."""

from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def is_loopback_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and parsed.hostname in LOOPBACK_HOSTS
    except ValueError:
        return False


def open_local_url(url: str | Request, *, timeout: float):
    return build_opener(ProxyHandler({})).open(url, timeout=timeout)
