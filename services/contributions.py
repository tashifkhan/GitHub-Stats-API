import asyncio
import base64
from datetime import date, datetime
import re
from typing import Dict, List, Optional, cast

import httpx

from core.token_pool import GITHUB_RESPONSE_HOOKS
from bs4 import BeautifulSoup
from fastapi import HTTPException

from models.analytics import LanguageData
from models.commits import CommitDetail
from models.profile import PinnedRepo
from models.pull_requests import OrganizationContribution, PullRequestDetail
from models.repositories import Contributor, ReleaseAsset, RepoDetail, RepoRelease
from models.stars import StarredList, StarsData

BASE_GITHUB_URL = "https://github.com"
GITHUB_API = "https://api.github.com"
STAR_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def github_headers(token: str) -> Dict[str, str]:
    headers = {"Accept": "application/vnd.github.v3+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def build_contribution_graph_query(user: str, year: int) -> str:
    start = f"{year}-01-01T00:00:00Z"
    end = f"{year}-12-31T23:59:59Z"
    return f"""
    query {{
        user(login: "{user}") {{
            createdAt
            contributionsCollection(from: "{start}", to: "{end}") {{
                contributionYears
                contributionCalendar {{
                    weeks {{
                        contributionDays {{
                            contributionCount
                            date
                        }}
                    }}
                }}
            }}
        }}
    }}
    """


# Years per GraphQL request. One request for every year is slow on busy accounts,
# and one per year spends a call on each.
YEARS_PER_QUERY = 5


def _years_query(user: str, years: List[int]) -> str:
    fields = """contributionYears
                contributionCalendar { weeks { contributionDays { contributionCount date } } }"""
    collections = "\n".join(
        f'''            y{year}: contributionsCollection(from: "{year}-01-01T00:00:00Z", to: "{year}-12-31T23:59:59Z") {{
                {fields}
            }}'''
        for year in years
    )
    return f'''
    query {{
        user(login: "{user}") {{
            createdAt
{collections}
        }}
    }}
    '''


async def _execute_graphql_query_with_client(
    client: httpx.AsyncClient, query: str, token: str
) -> httpx.Response:
    return await client.post(
        "https://api.github.com/graphql",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json={"query": query},
    )


class GitHubRefused(HTTPException):
    """Bad credentials or a rate limit. Asking again would fail the same way."""

    def __init__(self) -> None:
        super().__init__(status_code=502, detail="GitHub API error")


async def _graphql(client: httpx.AsyncClient, query: str, token: str) -> Dict:
    """The decoded reply, which may still carry GraphQL errors. Anything else is a 502."""
    try:
        response = await _execute_graphql_query_with_client(client, query, token)
        if response.status_code in (401, 403, 429):
            raise GitHubRefused()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="GitHub API error") from exc
    if response.status_code != 200 or not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail="GitHub API error")
    if any(error.get("type") == "RATE_LIMITED" for error in _errors(payload)):
        raise GitHubRefused()
    return payload


def _errors(payload: Dict) -> List[Dict]:
    errors = payload.get("errors")
    return [error for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []


def _user(payload: Dict) -> Optional[Dict]:
    data = payload.get("data")
    user = data.get("user") if isinstance(data, dict) else None
    return user if isinstance(user, dict) else None


def _collection(payload: Dict, field: str) -> Optional[Dict]:
    """One year's collection, or None when any part of it is missing or malformed."""
    for error in _errors(payload):
        path = error.get("path") or []
        # An error without a deeper path covers the whole answer.
        if len(path) < 2 or path[1] == field:
            return None
    try:
        collection = (_user(payload) or {})[field]
        weeks = collection["contributionCalendar"]["weeks"]
        complete = isinstance(weeks, list) and bool(weeks) and all(
            week["contributionDays"] and all(map(_valid_day, week["contributionDays"])) for week in weeks
        )
    except (KeyError, TypeError, ValueError):
        return None
    return collection if complete else None


def _valid_day(day: Dict) -> bool:
    date.fromisoformat(day["date"])
    count = day["contributionCount"]
    return type(count) is int and count >= 0  # type(), because True is an int too


def _missing_user(payload: Dict) -> bool:
    """True only when GitHub says so. An empty answer is a fault, not a missing user."""
    data, errors = payload.get("data"), _errors(payload)
    return (
        isinstance(data, dict)
        and "user" in data
        and data["user"] is None
        and bool(errors)
        and all(error.get("type") == "NOT_FOUND" for error in errors)
    )


async def _gather_or_cancel(calls):
    """Like gather, but a failure leaves no sibling running."""
    tasks = [asyncio.ensure_future(call) for call in calls]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def get_contribution_graphs(
    username: str, token: str, starting_year: Optional[int] = None
) -> Dict:
    """Every year's calendar, or an error. A missing year must not count as zero."""
    current_year = datetime.now().year

    async with httpx.AsyncClient(event_hooks=GITHUB_RESPONSE_HOOKS) as client:
        initial = await _graphql(
            client, await build_contribution_graph_query(username, current_year), token
        )
        if _missing_user(initial):
            raise HTTPException(status_code=404, detail="User not found or API error")
        created = (_user(initial) or {}).get("createdAt")
        if not isinstance(created, str) or not created[:4].isdigit():
            # A rate limit or outage must not be cached as an unknown user.
            raise HTTPException(status_code=502, detail="GitHub API error")

        minimum_year = max(starting_year or int(created[:4]), 2005)
        years = list(range(minimum_year, current_year + 1))
        semaphore = asyncio.Semaphore(6)

        async def fetch(query: str) -> Dict:
            async with semaphore:
                return await _graphql(client, query, token)

        async def fetch_batch(chunk: List[int]) -> Dict[int, Optional[Dict]]:
            try:
                payload = await fetch(_years_query(username, chunk))
            except GitHubRefused:
                raise
            except HTTPException:
                payload = {}
            return {year: _collection(payload, f"y{year}") for year in chunk}

        async def fetch_year(year: int) -> Dict:
            payload = await fetch(await build_contribution_graph_query(username, year))
            collection = _collection(payload, "contributionsCollection")
            if collection is None:
                raise HTTPException(status_code=502, detail="GitHub API error")
            return collection

        # The first response already holds the current year.
        found = {current_year: _collection(initial, "contributionsCollection")}
        past = [year for year in years if year != current_year]
        chunks = [past[i : i + YEARS_PER_QUERY] for i in range(0, len(past), YEARS_PER_QUERY)]
        for part in await _gather_or_cancel(fetch_batch(chunk) for chunk in chunks):
            found.update(part)

        # One bad year can fail a whole batch, so ask for the missing ones alone.
        missing = [year for year in years if found.get(year) is None]
        found.update(zip(missing, await _gather_or_cancel(fetch_year(year) for year in missing)))
        return {
            year: {"data": {"user": {"createdAt": created, "contributionsCollection": found[year]}}}
            for year in years
        }


def calculate_total_commits(contribution_data: Dict) -> int:
    total_commits = 0
    for year_data in contribution_data.values():
        weeks = (
            year_data.get("data", {})
            .get("user", {})
            .get("contributionsCollection", {})
            .get("contributionCalendar", {})
            .get("weeks", [])
        )
        for week in weeks:
            for day in week.get("contributionDays", []):
                total_commits += day.get("contributionCount", 0)
    return total_commits


def calculate_longest_streak(contribution_data: Dict) -> int:
    current_streak = 0
    longest_streak = 0
    all_days = []

    for year_data in contribution_data.values():
        weeks = (
            year_data.get("data", {})
            .get("user", {})
            .get("contributionsCollection", {})
            .get("contributionCalendar", {})
            .get("weeks", [])
        )
        for week in weeks:
            all_days.extend(week.get("contributionDays", []))

    all_days.sort(key=lambda x: x["date"])

    for day in all_days:
        if day["contributionCount"] > 0:
            current_streak += 1
            longest_streak = max(longest_streak, current_streak)
        else:
            current_streak = 0

    return longest_streak


def calculate_current_streak(contribution_data: Dict) -> int:
    """
    Calculates the current contribution streak from a user's GitHub contribution data.
    The current streak is the number of consecutive days where the user made at least
    one contribution, counting backwards from the most recent contribution day.

    Args:
        contribution_data: A dictionary containing the user's contribution data,
                          typically from the GitHub GraphQL API.

    Returns:
        The length of the current contribution streak in days.
    """
    all_days = []

    # Collect all contribution days from all years
    for year_data in contribution_data.values():
        weeks = (
            year_data.get("data", {})
            .get("user", {})
            .get("contributionsCollection", {})
            .get("contributionCalendar", {})
            .get("weeks", [])
        )
        for week in weeks:
            all_days.extend(week.get("contributionDays", []))

    if not all_days:
        return 0

    # Sort days by date in descending order (most recent first)
    all_days.sort(key=lambda x: x["date"], reverse=True)

    # Get today's date and the most recent data date
    today = datetime.now().date()
    most_recent_data_date = datetime.strptime(all_days[0]["date"], "%Y-%m-%d").date()

    # If the most recent data is more than 2 days old, no current streak
    days_diff = (today - most_recent_data_date).days
    if days_diff > 2:
        return 0

    current_streak = 0
    last_contribution_date = None

    # Calculate current streak from most recent day backwards
    for day in all_days:
        day_date = datetime.strptime(day["date"], "%Y-%m-%d").date()

        if day["contributionCount"] > 0:
            # If this is the first contribution or consecutive with the last one
            if last_contribution_date is None:
                current_streak = 1
                last_contribution_date = day_date
            else:
                days_between = (last_contribution_date - day_date).days
                if days_between <= 1:  # Consecutive or same day
                    current_streak += 1
                    last_contribution_date = day_date
                else:
                    # Gap found, current streak ends
                    break
        else:
            # No contribution on this day
            if last_contribution_date is not None:
                # Check if this gap is acceptable (only 1 day gap)
                gap_days = (last_contribution_date - day_date).days
                if gap_days > 1:
                    # Gap is too long, streak ends
                    break

    return current_streak
