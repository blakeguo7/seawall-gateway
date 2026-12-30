"""How often something may be done. Counted in memory: there is one gateway process."""

from __future__ import annotations

import math
import time
from typing import Callable

from gateway.errors import Problem


class RateLimit:
    """A bucket of tokens for every key: each use takes one, and they come back at a steady pace.

    So a short burst is fine, and in the long run nobody gets more than ``per_minute``.
    """

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._size = float(per_minute)
        self._pace = per_minute / 60
        self._clock = clock
        self._buckets: dict[object, tuple[float, float]] = {}  # key -> (tokens left, when counted)

    def take(self, key: object) -> None:
        now = self._clock()
        if len(self._buckets) > 10_000:
            self._forget_full_ones(now)
        left = self._left(key, now)
        if left < 1:
            wait = math.ceil((1 - left) / self._pace)
            raise Problem(429, "too_many_requests", f"too many requests; try again in {wait} s", retry_after=wait)
        self._buckets[key] = (left - 1, now)

    def _left(self, key: object, now: float) -> float:
        left, counted = self._buckets.get(key, (self._size, now))
        return min(self._size, left + (now - counted) * self._pace)

    def _forget_full_ones(self, now: float) -> None:
        self._buckets = {key: kept for key, kept in self._buckets.items() if self._left(key, now) < self._size}
