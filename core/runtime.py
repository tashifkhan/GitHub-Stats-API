"""Request-scoped clients, source deduplication, and a total request budget."""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

import httpx
from starlette.responses import JSONResponse

from core.cache_control import _no_store
from core.token_pool import GITHUB_RESPONSE_HOOKS

logger = logging.getLogger("stats_api")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=4.0,
        follow_redirects=True,
        event_hooks=GITHUB_RESPONSE_HOOKS,
        verify=ssl_context(),
    )


# Time for store writes when a request used its whole budget. Telemetry still
# has to fit after this and before Vercel's 10s limit.
DEFERRED_GRACE_SECONDS = 0.5


@dataclass
class RequestState:
    deadline: float
    client: httpx.AsyncClient
    tasks: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    deferred: list = field(default_factory=list)


state: ContextVar[RequestState | None] = ContextVar("stats_request", default=None)


def remaining(default=6.0):
    current = state.get()
    return max(0.001, current.deadline - time.monotonic()) if current else default


@lru_cache(maxsize=1)
def ssl_context():
    """Loading the CA bundle is most of the cost of a new client, so do it once."""
    return httpx.create_ssl_context()


async def defer(job):
    """Run ``job`` after the response is sent, or now when outside a request."""
    current = state.get()
    if current is None:
        await job()
    else:
        current.deferred.append(job)


async def run_deferred(current):
    """Finish store writes the caller did not have to wait for."""
    jobs, current.deferred = current.deferred, []
    if not jobs:
        return
    now = time.monotonic()
    current.deadline = max(current.deadline, now + DEFERRED_GRACE_SECONDS)
    try:
        await asyncio.wait_for(
            asyncio.gather(*(job() for job in jobs), return_exceptions=True),
            current.deadline - now,
        )
    except asyncio.TimeoutError:
        logger.warning("deferred store writes timed out count=%s", len(jobs))


@asynccontextmanager
async def http_client():
    current = state.get()
    if current:
        yield current.client
    else:
        async with _client() as client:
            yield client


async def once(key, producer):
    current = state.get()
    if current is None:
        return await producer()
    if key not in current.tasks:
        current.tasks[key] = asyncio.create_task(producer())
    return await current.tasks[key]


# Cold profile and repo routes need 10-14s before their first cached response.
# The function limit on this project is above that, so the budget sits under it
# rather than under the 10s that other Stats APIs run with.
DEFAULT_BUDGET_SECONDS = 25.0


def budget_seconds():
    try:
        return float(os.environ.get("REQUEST_BUDGET_SECONDS", DEFAULT_BUDGET_SECONDS))
    except ValueError:
        return DEFAULT_BUDGET_SECONDS


class RequestBudgetMiddleware:
    def __init__(self, app, seconds=None):
        self.app, self.seconds = app, seconds if seconds is not None else budget_seconds()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started, sent, status = time.monotonic(), False, 500
        async with _client() as client:
            current = RequestState(started + self.seconds, client)
            token = state.set(current)

            async def tracked(message):
                nonlocal sent, status
                if message["type"] == "http.response.start":
                    sent, status = True, message["status"]
                    # Service-level enrichment metadata does not change existing data shapes.
                    if current.meta:
                        headers = _no_store(list(message.get("headers", [])))
                        import json
                        headers.append((b"x-data-state", json.dumps(current.meta, separators=(",", ":")).encode()))
                        message["headers"] = headers
                await send(message)

            try:
                await asyncio.wait_for(self.app(scope, receive, tracked), self.seconds)
            except asyncio.TimeoutError:
                if sent:
                    raise
                response = JSONResponse(
                    {"status": "error", "message": "Upstream request deadline exceeded"},
                    status_code=504, headers=_no_store({}),
                )
                await response(scope, receive, tracked)
            finally:
                pending = [task for task in current.tasks.values() if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                await run_deferred(current)
                state.reset(token)
                logger.info("request route=%s status=%s elapsed_ms=%s", getattr(scope.get("route"), "path", "unmatched"), status, int((time.monotonic() - started) * 1000))
