"""Small pure saga vocabulary shared by the checkout boundary."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


TERMINAL_SAGA_STEPS = frozenset({"CONFIRMED", "DONE"})


def payment_ref(saga_id: UUID | str) -> str:
    return f"pay-{saga_id}"


@dataclass(frozen=True)
class SagaResult:
    order_id: str
    status: str
    payment_ref: str
