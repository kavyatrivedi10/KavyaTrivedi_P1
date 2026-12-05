"""HTTP-only client for the independent payment witness."""

from __future__ import annotations

from dataclasses import dataclass
import os

import httpx


@dataclass(frozen=True)
class PaymentResult:
    status: str
    charged: bool | None


async def charge(payment_ref: str, amount: str) -> PaymentResult:
    timeout = max(1, int(os.getenv("PAYMENT_TIMEOUT_MS", "500"))) / 1000
    url = os.getenv("PAYMENT_URL", "http://127.0.0.1:8003").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{url}/charge",
                json={"ref": payment_ref, "amount": amount},
            )
            body = response.json()
    except (httpx.HTTPError, ValueError):
        return PaymentResult("UNKNOWN", None)
    if response.status_code == 402 or body.get("status") == "DECLINED":
        return PaymentResult("DECLINED", False)
    if response.status_code == 200 and body.get("status") == "APPROVED":
        return PaymentResult("APPROVED", bool(body.get("charged", True)))
    return PaymentResult("UNKNOWN", body.get("charged"))


async def status(payment_ref: str) -> str | None:
    url = os.getenv("PAYMENT_URL", "http://127.0.0.1:8003").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=max(1, int(os.getenv("PAYMENT_TIMEOUT_MS", "500"))) / 1000) as client:
            response = await client.get(f"{url}/charge/{payment_ref}")
            body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return body.get("status")


async def cancel(payment_ref: str) -> str | None:
    url = os.getenv("PAYMENT_URL", "http://127.0.0.1:8003").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=max(1, int(os.getenv("PAYMENT_TIMEOUT_MS", "500"))) / 1000) as client:
            response = await client.post(f"{url}/cancel/{payment_ref}")
            return response.json().get("status")
    except (httpx.HTTPError, ValueError):
        return None
