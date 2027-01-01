"""Attribute repository stats to a single user's own commits.

The plain ``/repos/{owner}/{repo}/languages`` endpoint reports the whole
repository, which is misleading for forks (where the upstream project dwarfs the
user's patches) and for any repo with more than one contributor. Everything here
measures the lines the requested user authored or co-authored, by walking commits and
resolving each changed file to a language.

Cost control, in order of preference:

1. If the user's commit count in a repo fits the budget, every commit diff is
   read and the result is exact.
2. If it does not, report the measured sample without extrapolating its
   language mix to lifetime additions. Sampled results stay incomplete.
3. If commit diffs are unavailable entirely, exact user totals from contributor
   stats are returned without inventing a language mix from the whole project.

Per-repo results are cached in Redis keyed by the repo's ``pushed_at``, so a repo
is only re-measured after it receives new commits.

A full cold walk costs minutes, far more than a serverless request allows, so
every walk carries a :class:`Deadline`. Cached repos are always free; uncached
ones are measured newest-first until the deadline expires, after which the rest
resolve from cache or not at all. The result reports how much it covered, and
callers can expose that coverage without ever substituting whole-repo bytes.
"""

import asyncio
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core.token_pool import GITHUB_RESPONSE_HOOKS
from fastapi import HTTPException

from core import cache
from core.config import attribution_settings as settings
from models.attribution import (
    ContributionLanguageStats,
    LanguageContribution,
    RepoContribution,
)
from services.client import (
    GITHUB_API,
    github_headers,
    list_user_repositories,
    rate_limit_remaining,
)
from services.language_distribution import language_distribution
from services.language_map import detect_language, is_vendored

CACHE_VERSION = "v5"

_LAST_PAGE_RE = re.compile(r'<[^>]*[?&]page=(\d+)[^>]*>;\s*rel="last"')


class Deadline:
    """When a walk must stop issuing new requests.

    Two things end a walk: running out of wall-clock time, and running the
    GitHub hourly budget down to its floor. Work already in flight is allowed
    to finish either way -- this only gates *starting* more, which keeps the
    response inside the platform's function timeout instead of being killed
    mid-flight by the gateway.
    """

    def __init__(self, seconds: Optional[float], guard: Optional["RateLimitGuard"] = None):
        self._expires_at = None if seconds is None else time.monotonic() + seconds
        self._guard = guard

    @property
    def expired(self) -> bool:
        if self._guard is not None and self._guard.exhausted:
            return True
        return self._expires_at is not None and time.monotonic() >= self._expires_at

    @property
    def remaining(self) -> float:
        if self._guard is not None and self._guard.exhausted:
            return 0.0
        if self._expires_at is None:
            return float("inf")
        return max(0.0, self._expires_at - time.monotonic())


class RateLimitGuard:
    """Halts a walk once GitHub's hourly budget runs low.

    Attribution is by far the most request-hungry thing this API does, so
    without a floor one cold walk can spend the entire 5000/hour allowance and
    leave every other endpoint answering 403s until the window resets. Any
    response carrying a remaining-count keeps this up to date, so the walk
    notices the budget draining without spending a request to ask.
    """

    def __init__(self, floor: int):
        self._floor = floor
        self._tripped = False

    def observe(self, response: httpx.Response) -> None:
        self.observe_remaining(rate_limit_remaining(response))

    def observe_remaining(self, remaining: Optional[int]) -> None:
        if remaining is not None and remaining < self._floor:
            self._tripped = True

    @property
    def exhausted(self) -> bool:
        return self._tripped


class WalkProgress:
    """How much of a walk actually got settled.

    A repo is *resolved* once its contribution is known -- including the common
    case of a repo the user never committed to, which is a real answer even
    though it produces no numbers. It is *deferred* only when the deadline or
    cache-only mode stopped it from being measured at all. Keeping the two
    apart is what lets coverage reach 1.0 for a user whose repo list is full of
    projects they never pushed to.
    """

    def __init__(self) -> None:
        self.resolved = 0
        self.deferred = 0


class AttributionBudget:
    """Caps how many commit-detail requests a single user lookup may spend."""

    def __init__(self, max_commit_details: int):
        self._remaining = max(0, max_commit_details)
        self._lock = asyncio.Lock()

    async def take(self, requested: int) -> int:
        """Reserve up to ``requested`` calls, returning how many were granted."""
        async with self._lock:
            granted = min(requested, self._remaining)
            self._remaining -= granted
            return granted

    @property
    def remaining(self) -> int:
        return self._remaining


def _last_page(response: httpx.Response) -> Optional[int]:
    link = response.headers.get("Link")
    if not link:
        return None
    match = _LAST_PAGE_RE.search(link)
    return int(match.group(1)) if match else None


async def _count_user_commits(
    client: httpx.AsyncClient, owner: str, repo: str, username: str, token: str
) -> int:
    """Number of commits authored by ``username``, via the pagination header."""
    url = f"{GITHUB_API}/repos/{owner}/{repo}/commits"
    params = {"author": username, "per_page": "1"}
    try:
        response = await client.get(url, params=params, headers=github_headers(token))
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Commit count unavailable") from exc

    # Only 409 proves the repository is empty.
    if response.status_code == 409:
        return 0
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="Commit count unavailable")

    last = _last_page(response)
    if last is not None:
        return last

    payload = response.json()
    if not isinstance(payload, list):
        raise HTTPException(status_code=502, detail="Invalid commit count response")
    return len(payload)


async def _list_commit_shas(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    username: str,
    token: str,
    limit: int,
    deadline: "Deadline",
) -> List[str]:
    """Newest-first SHAs authored by ``username``, capped at ``limit``."""
    shas: List[str] = []
    url = f"{GITHUB_API}/repos/{owner}/{repo}/commits"
    page = 1

    while len(shas) < limit and not deadline.expired:
        per_page = min(100, limit)
        params = {"author": username, "per_page": str(per_page), "page": str(page)}
        try:
            response = await client.get(
                url, params=params, headers=github_headers(token)
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="Commit listing unavailable") from exc

        if response.status_code == 409:
            break
        if response.status_code != 200:
            raise HTTPException(status_code=502, detail="Commit listing unavailable")

        payload = response.json()
        if not isinstance(payload, list):
            raise HTTPException(status_code=502, detail="Invalid commit listing")
        if not payload:
            break

        for item in payload:
            if isinstance(item, dict) and item.get("sha"):
                shas.append(item["sha"])

        if len(payload) < per_page:
            break
        page += 1

    return shas[:limit]


@dataclass
class CoauthoredCommits:
    shas: List[str] = field(default_factory=list)
    count: int = 0
    additions: int = 0
    deletions: int = 0
    complete: bool = False


@dataclass
class AuthorshipScan:
    contributors: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    coauthors: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    complete: bool = False


def authorship_cache_key(repo: Dict[str, Any]) -> str:
    owner = (repo.get("owner") or {}).get("login")
    full_name = repo.get("full_name") or f"{owner}/{repo['name']}"
    version = repo.get("pushed_at") or repo.get("updated_at") or "head"
    return f"gh:authors:v1:{full_name}:{version}"


SCAN_PAGE_MAX = 100
SCAN_PAGE_MIN = 6
SCAN_GROW_AFTER = 10


def _is_timeout_error(errors) -> bool:
    text = " ".join(str(error.get("message", "")) for error in errors if isinstance(error, dict)).lower()
    return "timeout" in text or "timed out" in text or "took too long" in text


async def scan_commit_authors(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    token: str,
    deadline: "Deadline",
    guard: Optional["RateLimitGuard"] = None,
    checkpoint_key: Optional[str] = None,
) -> AuthorshipScan:
    """Count every resolved author once per default-branch commit.

    REST's author filter and contributor stats cover primary authors only.
    GraphQL's authors connection also resolves Co-authored-by trailers, even
    when their email is private. One shared scan supplies both the contributor
    list and the requested user's co-authored commit attribution.
    """
    result = AuthorshipScan()
    query = """
    query($owner: String!, $repo: String!, $after: String, $first: Int!) {
      repository(owner: $owner, name: $repo) {
        defaultBranchRef { target { ... on Commit {
          history(first: $first, after: $after) {
            nodes {
              oid additions deletions
              parents(first: 1) { totalCount }
              authors(first: 100) {
                nodes { user { login avatarUrl url } }
                pageInfo { hasNextPage }
              }
            }
            pageInfo { hasNextPage endCursor }
          }
        } } }
      }
    }
    """
    cursor = None
    seen: set[str] = set()
    # GitHub times out (502/504 or a timeout error) on history pages whose
    # commits carry large diff stats. Retrying the same page at the same size
    # fails forever, so shrink the page on a timeout and grow it back after.
    page_size = SCAN_PAGE_MAX
    good_pages = 0
    if checkpoint_key:
        checkpoint = await cache.get_json(checkpoint_key)
        if isinstance(checkpoint, dict):
            try:
                result = AuthorshipScan(**checkpoint["result"])
                cursor = checkpoint["cursor"]
                seen = set(checkpoint["seen"])
                page_size = int(checkpoint.get("pageSize", SCAN_PAGE_MAX))
                if result.complete:
                    return result
            except (KeyError, TypeError):
                result, cursor, seen = AuthorshipScan(), None, set()
    while not deadline.expired:
        try:
            response = await client.post(
                f"{GITHUB_API}/graphql",
                headers=github_headers(token),
                json={"query": query, "variables": {
                    "owner": owner, "repo": repo, "after": cursor, "first": page_size,
                }},
            )
            if guard is not None:
                guard.observe(response)
            if response.status_code in (502, 504) and page_size > SCAN_PAGE_MIN:
                page_size, good_pages = max(SCAN_PAGE_MIN, page_size // 2), 0
                continue
            if response.status_code != 200:
                break
            payload = response.json()
            if payload.get("errors"):
                if _is_timeout_error(payload["errors"]) and page_size > SCAN_PAGE_MIN:
                    page_size, good_pages = max(SCAN_PAGE_MIN, page_size // 2), 0
                    continue
                break
            repository = (payload.get("data") or {}).get("repository")
            if not isinstance(repository, dict):
                break
            branch = repository.get("defaultBranchRef")
            if branch is None:
                result.complete = True  # Empty repository.
                break
            history = branch["target"]["history"]
            # Validate the whole page before mutating totals. If an author list
            # is truncated, retrying this page must not count its prefix twice.
            if any(node["authors"]["pageInfo"]["hasNextPage"] for node in history["nodes"]):
                return result
            page_shas: set[str] = set()
            for commit in history["nodes"]:
                authors = commit["authors"]
                sha = commit["oid"]
                if sha in seen or sha in page_shas:
                    continue
                page_shas.add(sha)
                primary_user = (authors["nodes"][0].get("user") or {}) if authors["nodes"] else {}
                primary = (primary_user.get("login") or "").lower()
                unique_authors = {
                    actor["user"]["login"].lower(): actor["user"]
                    for actor in authors["nodes"] if actor.get("user") and actor["user"].get("login")
                }
                for login, user in unique_authors.items():
                    contributor = result.contributors.setdefault(login, {
                        "login": user["login"],
                        "avatar_url": user.get("avatarUrl") or "",
                        "html_url": user.get("url") or f"https://github.com/{user['login']}",
                        "contributions": 0,
                    })
                    contributor["contributions"] += 1
                    if login == primary:
                        continue
                    seen.add(sha)
                    coauthor = result.coauthors.setdefault(login, {
                        "shas": [], "count": 0, "additions": 0, "deletions": 0,
                    })
                    coauthor["count"] += 1
                    if len(coauthor["shas"]) < settings.max_commits_per_repo:
                        coauthor["shas"].append(sha)
                    if commit["parents"]["totalCount"] <= 1:
                        coauthor["additions"] += commit["additions"]
                        coauthor["deletions"] += commit["deletions"]
            page_info = history["pageInfo"]
            next_cursor = page_info["endCursor"]
            result.complete = not page_info["hasNextPage"]
            if not result.complete and (not next_cursor or next_cursor == cursor):
                break
            cursor = next_cursor
            # Grow back slowly. One large page through a heavy stretch of
            # history costs a full upstream timeout.
            good_pages += 1
            if good_pages >= SCAN_GROW_AFTER:
                page_size, good_pages = min(SCAN_PAGE_MAX, page_size * 2), 0
            if checkpoint_key:
                await cache.set_json(checkpoint_key, {
                    "result": asdict(result), "cursor": cursor, "seen": sorted(seen),
                    "pageSize": page_size,
                }, settings.cache_ttl_seconds)
            if result.complete:
                break
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            break
    return result


async def _list_coauthored_commits(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    username: str,
    token: str,
    deadline: "Deadline",
    guard: Optional["RateLimitGuard"] = None,
    checkpoint_key: Optional[str] = None,
) -> CoauthoredCommits:
    scan = await scan_commit_authors(client, owner, repo, token, deadline, guard, checkpoint_key)
    return CoauthoredCommits(**scan.coauthors.get(username.lower(), {}), complete=scan.complete)


# GitHub's hard limit on files returned for one commit, across all pages.
COMMIT_FILES_CAP = 3000


async def _fetch_commit_files(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    sha: str,
    token: str,
    semaphore: asyncio.Semaphore,
    deadline: "Deadline",
    guard: Optional["RateLimitGuard"] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Changed files for one commit. ``None`` when it should not be counted."""
    url = f"{GITHUB_API}/repos/{owner}/{repo}/commits/{sha}"
    files: List[Dict[str, Any]] = []
    visited: set[str] = set()
    async with semaphore:
        while url:
            if deadline.expired or url in visited:
                return None
            visited.add(url)
            try:
                response = await client.get(url, headers=github_headers(token))
                if guard is not None:
                    guard.observe(response)
                if response.status_code != 200:
                    return None
                payload = response.json()
            except (httpx.HTTPError, ValueError):
                return None
            if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
                return None
            parents = payload.get("parents")
            if isinstance(parents, list) and len(parents) > 1:
                return []
            files.extend(payload["files"])
            # GitHub lists at most 3000 files per commit and every retry gets
            # the same prefix, so returning None here kept the repo uncached
            # and its owner "pending" forever. Count the listed files instead.
            # Commits this large are nearly always vendored or generated code
            # (committing node_modules), which is_vendored() drops anyway.
            if len(files) >= COMMIT_FILES_CAP:
                return files[:COMMIT_FILES_CAP]
            match = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", ""))
            url = match.group(1) if match else ""
    return files


async def _fetch_contributor_totals(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    username: str,
    token: str,
    deadline: "Deadline",
) -> Optional[Dict[str, int]]:
    """The user's exact additions/deletions/commits plus the repo-wide totals.

    Returns ``None`` when GitHub cannot produce the stats (it computes them
    asynchronously and answers 202 while the job is queued).
    """
    url = f"{GITHUB_API}/repos/{owner}/{repo}/stats/contributors"

    payload: Any = None
    for attempt in range(settings.stats_retries):
        if deadline.expired:
            return None
        try:
            response = await client.get(url, headers=github_headers(token))
        except Exception:
            return None

        if response.status_code == 202:
            # GitHub is still computing. Only wait if the budget can absorb it.
            delay = settings.stats_retry_delay_seconds * (attempt + 1)
            if delay >= deadline.remaining:
                return None
            await asyncio.sleep(delay)
            continue
        if response.status_code != 200:
            return None

        try:
            payload = response.json()
        except ValueError:
            return None
        break

    if not isinstance(payload, list):
        return None

    target = username.lower()
    user_additions = user_deletions = user_commits = 0
    repo_additions = 0
    found = False

    for entry in payload:
        if not isinstance(entry, dict):
            continue

        author = entry.get("author")
        login = author.get("login", "") if isinstance(author, dict) else ""
        weeks = entry.get("weeks")
        if not isinstance(weeks, list):
            weeks = []

        additions = sum(int(week.get("a") or 0) for week in weeks if isinstance(week, dict))
        deletions = sum(int(week.get("d") or 0) for week in weeks if isinstance(week, dict))
        repo_additions += additions

        if login.lower() == target:
            found = True
            user_additions = additions
            user_deletions = deletions
            user_commits = int(entry.get("total") or 0)

    if not found:
        return {
            "user_additions": 0,
            "user_deletions": 0,
            "user_commits": 0,
            "repo_additions": repo_additions,
        }

    return {
        "user_additions": user_additions,
        "user_deletions": user_deletions,
        "user_commits": user_commits,
        "repo_additions": repo_additions,
    }


def _accumulate_files(
    files: List[Dict[str, Any]],
    additions_by_language: Dict[str, int],
    deletions_by_language: Dict[str, int],
    files_by_language: Dict[str, int],
) -> Tuple[int, int, int]:
    """Fold one commit's file list into the running per-language tallies."""
    additions = deletions = counted = 0

    for entry in files:
        if not isinstance(entry, dict):
            continue

        path = entry.get("filename") or ""
        if not path or is_vendored(path):
            continue

        language = detect_language(path)
        if not language:
            continue

        file_additions = int(entry.get("additions") or 0)
        file_deletions = int(entry.get("deletions") or 0)

        additions_by_language[language] = (
            additions_by_language.get(language, 0) + file_additions
        )
        deletions_by_language[language] = (
            deletions_by_language.get(language, 0) + file_deletions
        )
        files_by_language[language] = files_by_language.get(language, 0) + 1

        additions += file_additions
        deletions += file_deletions
        counted += 1

    return additions, deletions, counted


def _scale(totals: Dict[str, int], target_total: int) -> Dict[str, int]:
    """Rescale a language distribution so it sums to ``target_total``."""
    current = sum(totals.values())
    if current <= 0 or target_total <= 0:
        return dict(totals)

    factor = target_total / current
    return {name: max(1, round(value * factor)) for name, value in totals.items()}


def _build_language_list(
    additions_by_language: Dict[str, int],
    files_by_language: Dict[str, int],
    excluded: Optional[List[str]],
) -> List[LanguageContribution]:
    return [
        LanguageContribution(
            name=name,
            percentage=percentage,
            lines=lines,
            files=files_by_language.get(name, 0),
        )
        for name, lines, percentage in language_distribution(additions_by_language, excluded)
    ]


def _explain(
    progress: WalkProgress,
    guard: RateLimitGuard,
    cache_enabled: bool,
    cache_only: bool,
) -> Tuple[str, str]:
    """Say why a walk stopped where it did.

    An empty breakdown is ambiguous on its own -- exhausted GitHub quota, a
    cold cache and a missing Redis all look the same from outside -- and that
    ambiguity is expensive to debug in production. Worst cause wins, since a
    tripped rate limit explains the thin coverage that follows from it.
    """
    if guard.exhausted:
        return (
            "rate_limited",
            "GitHub API quota ran low, so attribution stopped early to leave "
            "budget for other endpoints. Retry after the hourly reset.",
        )

    if progress.deferred == 0:
        return "complete", "Every eligible repository was measured."

    if not cache_enabled:
        return (
            "cache_disabled",
            "REDIS_URL is not set, so measurements cannot persist between "
            "requests and coverage will never build up. Set it to enable "
            "attributed language stats.",
        )

    if cache_only:
        return (
            "deadline",
            "Served from cache only. Warm the rest with "
            "scripts/warm_attribution.py or the breakdown endpoint.",
        )

    return (
        "deadline",
        "The time budget ran out before every repository was measured. "
        "Call again to continue from the cached results.",
    )


def _cache_key(full_name: str, username: str, version_token: str) -> str:
    return f"gh:attr:{CACHE_VERSION}:{full_name}:{username.lower()}:{version_token}"


def _name_and_owner(repo: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    owner = repo.get("owner")
    return repo.get("name"), owner.get("login") if isinstance(owner, dict) else None


def _repo_cache_key(repo: Dict[str, Any], username: str) -> Optional[str]:
    """Where one repo's measurement is stored. A push changes the key."""
    name, owner = _name_and_owner(repo)
    if not name or not owner:
        return None
    version_token = str(repo.get("pushed_at") or repo.get("updated_at") or "head")
    return _cache_key(repo.get("full_name") or f"{owner}/{name}", username, version_token)


async def analyze_repo_contribution(
    client: httpx.AsyncClient,
    repo: Dict[str, Any],
    username: str,
    token: str,
    budget: AttributionBudget,
    semaphore: asyncio.Semaphore,
    deadline: Optional[Deadline] = None,
    cache_only: bool = False,
    progress: Optional[WalkProgress] = None,
    guard: Optional[RateLimitGuard] = None,
    prefetched: Optional[Dict[str, Any]] = None,
) -> Optional[RepoContribution]:
    """Measure what ``username`` personally contributed to a single repository.

    Returns the cached measurement when there is one. Otherwise measures the
    repo, unless ``cache_only`` is set or ``deadline`` has expired -- in which
    case it returns ``None`` and the caller treats the repo as unmeasured.

    ``prefetched`` holds cached measurements the caller already read, by key.
    """
    deadline = deadline or Deadline(None)
    progress = progress or WalkProgress()

    name, owner = _name_and_owner(repo)
    cache_key = _repo_cache_key(repo, username)
    if cache_key is None:
        progress.resolved += 1
        return None

    full_name = repo.get("full_name") or f"{owner}/{name}"
    is_fork = bool(repo.get("fork"))

    cached = prefetched.get(cache_key) if prefetched is not None else None
    if not cached and (
        prefetched is None or not (cache_only or deadline.expired)
    ):
        # About to measure, which costs far more than one read, so look again:
        # the batch read may have failed, or another run may have finished this
        # repo since.
        cached = await cache.get_json(cache_key)
    if cached and cached.get("none"):
        # Settled earlier: the user has no commits here at this push.
        progress.resolved += 1
        return None
    if cached:
        try:
            restored = RepoContribution.model_validate(cached)
            progress.resolved += 1
            return restored
        except Exception:
            pass

    # Nothing cached, and no budget left to measure it now. A later call will
    # pick this repo up once the earlier ones are cached and cost nothing.
    if cache_only or deadline.expired:
        progress.deferred += 1
        return None

    # List first, then reserve budget for exactly the commits that exist. Sizing
    # the reservation from the listing keeps a repo with five commits from
    # holding 200 slots that another repo needs.
    shas = await _list_commit_shas(
        client, owner, name, username, token, settings.max_commits_per_repo, deadline
    )

    # A listing that stopped short of the cap has already enumerated every
    # commit, so the separate count request is only needed when it filled up.
    if len(shas) < settings.max_commits_per_repo:
        total_user_commits = len(shas)
    else:
        total_user_commits = await _count_user_commits(
            client, owner, name, username, token
        )

    coauthored = await _list_coauthored_commits(
        client, owner, name, username, token, deadline, guard,
        checkpoint_key=authorship_cache_key(repo),
    )
    primary_commits = total_user_commits
    total_user_commits += coauthored.count
    # Each SHA gets one diff request, including when it appears in both lists.
    shas = list(dict.fromkeys(coauthored.shas + shas))[:settings.max_commits_per_repo]

    if total_user_commits == 0:
        # A repo the user never committed to is settled, not deferred -- but an
        # empty listing also happens when the deadline cut the paging short, and
        # that repo still needs measuring on a later call.
        if deadline.expired or not coauthored.complete:
            progress.deferred += 1
        else:
            # Cache the empty result too. Otherwise a cache-only read counts
            # this repo as unmeasured forever and the user never completes.
            await cache.set_json(cache_key, {"none": True}, settings.cache_ttl_seconds)
            progress.resolved += 1
        return None

    granted = await budget.take(len(shas))
    shas = shas[:granted]
    truncated = granted < total_user_commits or not coauthored.complete

    additions_by_language: Dict[str, int] = {}
    deletions_by_language: Dict[str, int] = {}
    files_by_language: Dict[str, int] = {}
    measured_additions = measured_deletions = measured_files = 0
    diffs_complete = True

    if shas:
        file_lists = await asyncio.gather(
            *(
                _fetch_commit_files(
                    client, owner, name, sha, token, semaphore, deadline, guard
                )
                for sha in shas
            )
        )
        for files in file_lists:
            if files is None:
                diffs_complete = False
                truncated = True
            if not files:
                continue
            commit_additions, commit_deletions, commit_files = _accumulate_files(
                files, additions_by_language, deletions_by_language, files_by_language
            )
            measured_additions += commit_additions
            measured_deletions += commit_deletions
            measured_files += commit_files

    stats = await _fetch_contributor_totals(
        client, owner, name, username, token, deadline
    )

    if stats:
        stats = dict(stats)
        stats["user_additions"] += coauthored.additions
        stats["user_deletions"] += coauthored.deletions
    elif primary_commits == 0 and coauthored.count:
        stats = {
            "user_additions": coauthored.additions,
            "user_deletions": coauthored.deletions,
            "repo_additions": 0,
        }

    method = "commits"
    additions = measured_additions
    deletions = measured_deletions
    files_changed = measured_files

    if not additions_by_language:
        # No usable diffs. Contributor stats can still supply the user's exact
        # totals, but the whole-repo language endpoint cannot say which part
        # they wrote. Keep the language list empty instead of attributing
        # upstream or co-contributor code to this user.
        if (not stats or stats["user_additions"] <= 0) and truncated:
            diffs_complete = False
        if stats and stats["user_additions"] > 0:
            additions = stats["user_additions"]
            deletions = stats["user_deletions"]
            method = "contributor_stats"

    elif truncated:
        # A recent sample cannot establish the language mix of old commits.
        # Keep measured language lines separate from contributor-wide totals.
        method = "sampled"
    if stats and truncated and stats["user_additions"] > measured_additions:
        additions = stats["user_additions"]
        deletions = stats["user_deletions"]

    contribution_percentage: Optional[float] = None
    if stats and stats["repo_additions"] > 0:
        numerator = additions if coauthored.count and not truncated else stats["user_additions"]
        contribution_percentage = round((numerator / stats["repo_additions"]) * 100, 2)

    contribution = RepoContribution(
        repo=name,
        owner=owner,
        full_name=full_name,
        is_fork=is_fork,
        url=repo.get("html_url"),
        commits=total_user_commits,
        additions=additions,
        deletions=deletions,
        files_changed=files_changed,
        languages=_build_language_list(additions_by_language, files_by_language, None),
        contribution_percentage=contribution_percentage,
        method=method,
        truncated=truncated,
    )

    if truncated or deadline.expired or not coauthored.complete or not diffs_complete:
        # Incomplete discovery or failed diffs must not persist for the TTL.
        progress.deferred += 1
        return contribution

    await cache.set_json(
        cache_key, contribution.model_dump(), settings.cache_ttl_seconds
    )
    progress.resolved += 1
    return contribution


async def get_user_contributions(
    username: str,
    token: str,
    excluded_languages: Optional[List[str]] = None,
    include_forks: bool = True,
    include_repositories: bool = True,
    deadline_seconds: Optional[float] = None,
    cache_only: bool = False,
) -> ContributionLanguageStats:
    """Aggregate every repository's per-user attribution into one breakdown.

    ``deadline_seconds`` caps the wall-clock time spent measuring uncached
    repos; ``cache_only`` measures nothing and reports only what is already
    cached. Either way the result says how many repos it covered, so callers
    can decide whether the language mix is representative enough to serve.
    """
    async with httpx.AsyncClient(
        event_hooks=GITHUB_RESPONSE_HOOKS,
        timeout=settings.request_timeout_seconds,
    ) as client:
        repos, remaining = await list_user_repositories(
            client,
            username,
            token,
            sort="pushed",
            repo_type="all",
        )
        if not repos:
            return ContributionLanguageStats(username=username)

        candidates = [
            repo
            for repo in repos
            if isinstance(repo, dict)
            and not repo.get("archived")
            and (include_forks or not repo.get("fork"))
        ]
        budget = AttributionBudget(settings.max_commit_details)
        semaphore = asyncio.Semaphore(settings.concurrency)
        guard = RateLimitGuard(settings.rate_limit_floor)
        guard.observe_remaining(remaining)
        deadline = Deadline(deadline_seconds, guard)
        repo_slots = asyncio.Semaphore(settings.repo_concurrency)
        progress = WalkProgress()
        # Read every cached measurement up front. One read per repo took longer
        # than the whole request for accounts with hundreds of repos.
        keys = [key for repo in candidates if (key := _repo_cache_key(repo, username))]
        prefetched = dict(zip(keys, await cache.get_many(keys)))

        async def measure(repo: Dict[str, Any]) -> Optional[RepoContribution]:
            async with repo_slots:
                return await analyze_repo_contribution(
                    client,
                    repo,
                    username,
                    token,
                    budget,
                    semaphore,
                    deadline=deadline,
                    cache_only=cache_only,
                    progress=progress,
                    guard=guard,
                    prefetched=prefetched,
                )

        # Candidates are newest-pushed first, so when the deadline cuts the walk
        # short the repos that were measured are the ones the user works in now.
        results = await asyncio.gather(
            *(measure(repo) for repo in candidates),
            return_exceptions=True,
        )

    contributions = [
        result
        for result in results
        if isinstance(result, RepoContribution)
    ]
    # A failed repo task is missing coverage, not a repository to omit from
    # the denominator. Otherwise gather failures can look like 100% coverage.
    progress.deferred += sum(isinstance(result, BaseException) for result in results)

    additions_by_language: Dict[str, int] = {}
    files_by_language: Dict[str, int] = {}
    for contribution in contributions:
        for language in contribution.languages:
            additions_by_language[language.name] = (
                additions_by_language.get(language.name, 0) + language.lines
            )
            files_by_language[language.name] = (
                files_by_language.get(language.name, 0) + language.files
            )

    contributions.sort(key=lambda item: item.additions, reverse=True)
    considered = progress.resolved + progress.deferred
    cache_enabled = cache.redis_enabled()
    status, message = _explain(progress, guard, cache_enabled, cache_only)

    return ContributionLanguageStats(
        username=username,
        languages=_build_language_list(
            additions_by_language, files_by_language, excluded_languages
        ),
        total_additions=sum(item.additions for item in contributions),
        total_deletions=sum(item.deletions for item in contributions),
        total_commits=sum(item.commits for item in contributions),
        files_changed=sum(item.files_changed for item in contributions),
        repos_analyzed=len(contributions),
        forks_analyzed=sum(1 for item in contributions if item.is_fork),
        repos_skipped=0,
        commits_sampled=settings.max_commit_details - budget.remaining,
        truncated=any(item.truncated for item in contributions),
        repos_considered=considered,
        coverage=round(progress.resolved / considered, 4) if considered else 0.0,
        partial=progress.deferred > 0,
        status=status,
        message=message,
        cache_enabled=cache_enabled,
        repositories=contributions if include_repositories else [],
    )
