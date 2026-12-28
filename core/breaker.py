"""A pause switch for an outside service (a payment gateway, the identity check).

When a service has failed several times in a row (cannot be reached, times out, answers with a server error), calls to it stop for
a minute: the person gets a plain message at once instead of waiting 25 seconds for every click, and the service is not hammered
while it is down. After the pause one call is let through; if it works the switch closes, if it fails the pause starts again.
A refusal that is a normal answer (wrong amount, bad key, 4xx) is not a failure. The memory belongs to one running server process."""

from __future__ import annotations

import threading
import time

from django.conf import settings

_all: list = []


class Breaker:
    def __init__(self, name: str, failures: int = 5, cool_seconds: int = 60, clock=time.monotonic):
        self.name, self.failures, self.cool_seconds, self.clock = name, failures, cool_seconds, clock
        self.count, self.open_until = 0, 0.0
        self._lock = threading.Lock()
        _all.append(self)

    def _on(self) -> bool:
        return getattr(settings, "CRM_BREAKERS_ON", True)

    def is_open(self) -> bool:
        return self._on() and self.clock() < self.open_until

    def check(self, error_class, what: str) -> None:
        """Raise error_class at once while the pause lasts."""
        if self.is_open():
            raise error_class(f"{what} is not answering at the moment, so we are not trying again for a minute. Nothing was changed. Please try again soon.")

    def good(self) -> None:
        with self._lock:
            self.count, self.open_until = 0, 0.0

    def bad(self) -> None:
        with self._lock:
            self.count += 1
            if self.count >= self.failures:
                self.open_until = self.clock() + self.cool_seconds
                self.count = self.failures - 1           # after the pause, one more failure starts it again

    def reset(self) -> None:
        self.good()


def snapshot() -> list[dict]:
    return [{"name": b.name, "open": b.is_open()} for b in _all]


def reset_all() -> None:
    for b in _all:
        b.reset()
