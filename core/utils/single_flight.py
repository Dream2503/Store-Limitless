"""Coalesce identical in-flight byte-range loads without cancelling other waiters."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from typing import Generic, TypeVar
from weakref import WeakKeyDictionary

T = TypeVar("T")


@dataclass(slots=True)
class _Flight(Generic[T]):
    task: asyncio.Task[T]
    consumers: int = 0


class SingleFlight(Generic[T]):
    """Event-loop-local in-flight map. This is not a persistent cache.

    Keys must include the authorized immutable remote object identity, exact byte
    range and any relevant content version. Authorize before calling run().
    The operation of the first waiter owns upstream metrics. Other waiters must
    not count the shared network bytes as additional physical downloads.
    """

    def __init__(self, max_flights: int = 64):
        if max_flights < 1:
            raise ValueError("max_flights must be positive")
        self.max_flights = max_flights
        self._loops: WeakKeyDictionary = WeakKeyDictionary()

    async def run(self, key: Hashable, operation: Callable[[], Awaitable[T]]) -> T:
        loop = asyncio.get_running_loop()
        flights = self._loops.setdefault(loop, {})
        flight = flights.get(key)
        if flight is None:
            if len(flights) >= self.max_flights:
                # Fail open for an unrelated key: caller's existing download
                # scheduler still governs concurrency. Never retain unbounded keys.
                return await operation()

            async def invoke() -> T:
                return await operation()

            flight = _Flight(loop.create_task(invoke()))
            flights[key] = flight
        flight.consumers += 1
        try:
            return await asyncio.shield(flight.task)
        finally:
            flight.consumers -= 1
            if flight.consumers == 0:
                if flights.get(key) is flight:
                    del flights[key]
                if not flight.task.done():
                    flight.task.cancel()
                # Retrieve exceptions and finish cleanup, even if all waiters leave.
                await asyncio.gather(flight.task, return_exceptions=True)
