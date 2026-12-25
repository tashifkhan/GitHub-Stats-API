"""Source cache with request deduplication, owner-safe leases and stale fallback."""
import asyncio
import hashlib
import json
import time
import uuid
from fastapi import HTTPException
from core.cache import command, get_json, set_json_if_newer, redis_enabled
from core.runtime import defer, once, remaining, state

RELEASE = "if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0"
# Kept back from a deferred write so a failed one can still release its lease.
RELEASE_RESERVE = 0.2

async def _store(key, entry, ttl, owner):
    """Write once the response is out. The entry outlives the 10s lease, so the
    lease only has to be released when the write fails."""
    async def write():
        try:
            stored = await asyncio.wait_for(
                set_json_if_newer(key, entry, ttl), max(0.05, remaining() - RELEASE_RESERVE)
            )
        except Exception:  # includes the timeout; the store is optional
            stored = None
        if stored is None and owner:
            await command("eval", RELEASE, 1, key + ":lease", owner)

    await defer(write)


async def source(key, producer, ttl=300, stale_ttl=3600):
    key = 'source:v1:' + hashlib.sha256(key.encode()).hexdigest()
    async def load():
        cached = await get_json(key)
        if cached and time.time() - cached['at'] < ttl:
            return cached['data']
        owner = uuid.uuid4().hex
        locked = await command('set', key+':lease', owner, ex=10, nx=True) if redis_enabled() else None
        if redis_enabled() and not locked:
            if cached:
                current = state.get()
                if current: current.meta['source'] = {'status': 'stale', 'updatedAt': cached['at']}
                return cached['data']
            # Bounded coalescing. A failed cache must not cause an unbounded wait.
            for _ in range(3):
                await asyncio.sleep(.05)
                shared = await get_json(key)
                if shared: return shared['data']
        try:
            data = await producer()
            await _store(key, {'at': time.time(), 'data': data}, stale_ttl, owner if locked else None)
            locked = None
            return data
        except (HTTPException, TimeoutError):
            if cached:
                current = state.get()
                if current: current.meta['source'] = {'status': 'stale', 'updatedAt': cached['at']}
                return cached['data']
            raise
        finally:
            if locked: await command('eval', RELEASE, 1, key+':lease', owner)
    return await once(key, load)
