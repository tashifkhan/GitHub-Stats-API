"""Accounts with hundreds of repos must not cost one store trip per repo."""

import asyncio

import httpx
import pytest
from fastapi import HTTPException

from core import cache
from services import attribution
from services.client import list_user_repositories


def repo(number, **extra):
    return {
        "name": f"r{number}",
        "full_name": f"octo/r{number}",
        "owner": {"login": "octo"},
        "pushed_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def measurement(number):
    return attribution.RepoContribution(
        repo=f"r{number}", owner="octo", full_name=f"octo/r{number}", is_fork=False,
        commits=1, additions=10, deletions=0, files_changed=1, languages=[], method="commits",
    ).model_dump()


@pytest.fixture
def store(monkeypatch):
    data, calls = {}, []

    async def command(name, *args, **kwargs):
        calls.append((name, args))
        if name == "mget":
            return [data.get(key) for key in args[0]]
        if name == "get":
            return data.get(args[0])

    monkeypatch.setattr(cache, "command", command)
    return data, calls


def listing(monkeypatch, repos):
    async def fake(*args, **kwargs):
        return repos, None

    monkeypatch.setattr(attribution, "list_user_repositories", fake)


def test_a_cache_only_walk_reads_the_store_in_batches(monkeypatch, store):
    import json

    data, calls = store
    repos = [repo(number) for number in range(343)]
    for number in range(343):
        key = attribution._repo_cache_key(repos[number], "Octo")
        if number % 3 == 0:
            data[key] = json.dumps(measurement(number))
        elif number % 3 == 1:
            data[key] = json.dumps({"none": True})
    listing(monkeypatch, repos)

    result = asyncio.run(attribution.get_user_contributions("Octo", "t", cache_only=True))

    assert [name for name, _ in calls] == ["mget"] * 4
    assert result.total_commits == 115
    assert result.repos_considered == 343
    assert result.coverage == pytest.approx(229 / 343, abs=0.001)


def test_a_repo_is_read_again_before_it_is_measured(monkeypatch, store):
    # The batch read can fail, and measuring costs many GitHub calls.
    data, calls = store
    found = repo(1)

    async def get_many(keys):
        return [None] * len(keys)

    async def get_json(key):
        calls.append(("get_json", key))
        return measurement(1)

    listing(monkeypatch, [found])
    monkeypatch.setattr(cache, "get_many", get_many)
    monkeypatch.setattr(cache, "get_json", get_json)
    result = asyncio.run(attribution.get_user_contributions("octo", "t"))

    assert calls == [("get_json", attribution._repo_cache_key(found, "octo"))]
    assert result.total_commits == 1


def test_a_repo_without_an_owner_is_settled_without_a_read(monkeypatch, store):
    _, calls = store
    listing(monkeypatch, [{"name": "orphan"}])
    result = asyncio.run(attribution.get_user_contributions("octo", "t", cache_only=True))
    assert calls == []
    assert result.coverage == 1.0


def pages(total, *, link=True, fail=None, refusal=None):
    """GitHub's repo list for ``total`` repos, and the most calls open at once."""
    last = max(1, -(-total // 100))
    seen = {"open": 0, "most": 0, "pages": []}

    async def handler(request):
        page = int(request.url.params["page"])
        seen["pages"].append(page)
        seen["open"] += 1
        seen["most"] = max(seen["most"], seen["open"])
        if refusal and page > fail:
            await asyncio.sleep(30)  # stalled, so waiting for it would show
        await asyncio.sleep(0.02 / page)  # later pages answer first
        seen["open"] -= 1
        if page == fail:
            return refusal or httpx.Response(502)
        headers = {"x-ratelimit-remaining": str(5000 - page)}
        if link and page < last:
            headers["Link"] = f'<https://api.github.com/user/1/repos?per_page=100&page={last}>; rel="last"'
        start = (page - 1) * 100
        return httpx.Response(200, json=[repo(n) for n in range(start, min(start + 100, total))], headers=headers)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await list_user_repositories(client, "octo", "t")

    return run, seen


@pytest.mark.parametrize("link", [True, False])
@pytest.mark.parametrize("total", [0, 1, 99, 100, 101, 343, 1000])
def test_every_page_is_kept_in_order(total, link):
    run, seen = pages(total, link=link)
    repos, remaining = asyncio.run(run())
    assert [item["name"] for item in repos] == [f"r{n}" for n in range(total)]
    assert remaining == 5000 - max(seen["pages"])
    assert sorted(seen["pages"]) == list(range(1, max(seen["pages"]) + 1))


def test_pages_after_the_first_are_fetched_together_but_not_all_at_once():
    run, seen = pages(1500)
    asyncio.run(run())
    assert 2 <= seen["most"] <= 6


def test_a_failed_page_fails_the_listing():
    # Dropping it would report a partial account as a complete one.
    run, _ = pages(500, fail=3)
    with pytest.raises(HTTPException):
        asyncio.run(run())


@pytest.mark.parametrize("status", [403, 429])
def test_nothing_is_requested_after_github_says_stop(status):
    refusal = httpx.Response(status, headers={"retry-after": "60"}, json={"message": "slow down"})
    run, seen = pages(1500, fail=2, refusal=refusal)

    async def timed():
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(run(), 2)
        assert len(asyncio.all_tasks()) == 1  # every other page was cancelled
        return error.value.status_code

    assert asyncio.run(timed()) == 503
    # Page 1, then the six that were already on their way.
    assert sorted(seen["pages"]) == [1, 2, 3, 4, 5, 6, 7]


def test_cancelling_the_listing_cancels_its_pages():
    run, seen = pages(1500, fail=99, refusal=httpx.Response(429))

    async def cancelled():
        task = asyncio.create_task(run())
        while len(seen["pages"]) < 3:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(cancelled())
