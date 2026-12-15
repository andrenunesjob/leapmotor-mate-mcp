"""Request admission state; all mutations run in the serving event loop."""
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from mcp.server.streamable_http import GET_STREAM_KEY

from .results import Error, ToolError


_POST_KEY = re.compile(r"[A-Za-z0-9-][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)


def post_key(value):
    # Mirror the pinned SDK's str(id) correlation, but only admit IDs in the
    # application's POST namespace. The SDK's standalone stream has its own key.
    if type(value) not in (str, int):
        raise ValueError("invalid request identifier")
    key = str(value)
    if key == GET_STREAM_KEY or not _POST_KEY.fullmatch(key):
        raise ValueError("invalid request identifier")
    return key


class Budget:
    def __init__(self, *, now):
        self.window = math.floor(now / 60)
        self.used = 0
        self.held = set()

    def _roll(self, now):
        window = math.floor(now / 60)
        if window != self.window:
            self.window, self.used = window, 0

    def _capacity(self, limit, now, slots):
        self._roll(now)
        if self.used + len(self.held) + slots > limit:
            raise ToolError(Error.RATE_LIMITED, retry_in=max(1, math.ceil((self.window + 1) * 60 - now)))

    def charge(self, limit, *, now):
        self._capacity(limit, now, 1)
        self.used += 1

    def reserve(self, limit, *, now):
        self._capacity(limit, now, 1)
        reservation = object()
        self.held.add(reservation)
        return reservation

    def open_session(self, limit, *, now):
        self._capacity(limit, now, 2)
        self.used += 1
        return self.reserve(limit, now=now)

    def use(self, reservation, limit, *, now):
        if reservation not in self.held:
            raise KeyError("reservation is no longer active")
        self._capacity(limit, now, 0)
        self.held.remove(reservation)
        self.used += 1

    def release(self, reservation):
        self.held.discard(reservation)


@dataclass(eq=False)
class Exchange:
    key: str
    method: str
    cancel: object = None
    start_gate: object = None
    response_seen: bool = False
    after_response: Callable[[], None] | None = None
    running: bool = False
    worker_finished: bool = False
    http_open: bool = True
    elicitation_slot: object = None
    elicitation_id: int | None = None

    def prevent_start(self):
        if self.start_gate is not None:
            self.start_gate.cancel()


@dataclass(eq=False)
class Session:
    id: str
    digest: bytes = field(repr=False)
    version: str
    budget: Budget
    initialized_slot: object
    confirmation_mode: str = "deny"
    initialized: bool = False
    get_open: bool = False
    exchanges: dict[str, Exchange] = field(default_factory=dict)
    expiries: float = 0

    def release_exchange(self, exchange):
        exchange.prevent_start()
        self.budget.release(exchange.elicitation_slot)
        exchange.elicitation_slot = None
        exchange.elicitation_id = None
        if self.exchanges.get(exchange.key) is exchange:
            del self.exchanges[exchange.key]

    def release(self):
        self.budget.release(self.initialized_slot)
        for exchange in tuple(self.exchanges.values()):
            self.release_exchange(exchange)
            if exchange.cancel is not None:
                exchange.cancel.cancel()
