import hashlib
import hmac
import ipaddress
import socket
import time
from urllib.parse import urlsplit

import httpx

from app.agents.executor.exceptions import DeliveryError
from app.core.config import settings


def _configured_url(provider: str) -> str:
    if provider == "n8n":
        value = settings.N8N_WEBHOOK_URL
    elif provider == "zapier":
        value = settings.ZAPIER_CATCH_HOOK_URL
    else:
        raise DeliveryError("UNSUPPORTED_WEBHOOK_PROVIDER")
    if not value:
        raise DeliveryError("WEBHOOK_PROVIDER_NOT_CONFIGURED")
    return value


def validate_external_destination(url: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.port not in (None, 443)
    ):
        raise DeliveryError("UNSAFE_WEBHOOK_DESTINATION")
    hostname = parsed.hostname.rstrip(".").casefold()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise DeliveryError("UNSAFE_WEBHOOK_DESTINATION")
    try:
        records = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        addresses = {ipaddress.ip_address(record[4][0]) for record in records}
    except (OSError, ValueError):
        raise DeliveryError("WEBHOOK_DNS_LOOKUP_FAILED", retryable=True) from None
    if not addresses or any(not address.is_global for address in addresses):
        raise DeliveryError("UNSAFE_WEBHOOK_DESTINATION")


def _signature(payload: dict, timestamp: str) -> str | None:
    secret = settings.AGENT6_WEBHOOK_SIGNING_SECRET
    if secret is None or not secret.get_secret_value():
        return None
    import json

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signed = timestamp.encode("ascii") + b"." + body
    digest = hmac.new(
        secret.get_secret_value().encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return f"sha256={digest}"


async def deliver_webhook(
    provider: str, payload: dict, client: httpx.AsyncClient
) -> dict:
    if provider == "mock":
        return {"status": "SIMULATED", "result": {"mode": "mock"}}
    url = _configured_url(provider)
    validate_external_destination(url)
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Agent6-Event-ID": str(payload["event_id"]),
        "X-Agent6-Timestamp": timestamp,
    }
    signature = _signature(payload, timestamp)
    if signature:
        headers["X-Agent6-Signature"] = signature
    timeout = httpx.Timeout(
        timeout=settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS,
        connect=min(3.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS),
        read=settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS,
        write=settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS,
        pool=min(3.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS),
    )
    try:
        response = await client.post(
            url,
            json=payload,
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise DeliveryError("WEBHOOK_TIMEOUT", retryable=True) from None
    except httpx.HTTPError:
        raise DeliveryError("WEBHOOK_CONNECTION_FAILED", retryable=True) from None
    if response.status_code >= 500 or response.status_code in {408, 425, 429}:
        raise DeliveryError(
            "WEBHOOK_TRANSIENT_FAILURE",
            retryable=True,
            response_status=response.status_code,
        )
    if response.status_code >= 400:
        raise DeliveryError(
            "WEBHOOK_REJECTED",
            response_status=response.status_code,
        )
    return {
        "status": "DELIVERED",
        "response_status": response.status_code,
        "provider_reference": response.headers.get("x-request-id"),
        "result": {"meaning": "The configured webhook endpoint returned a successful HTTP status."},
    }
