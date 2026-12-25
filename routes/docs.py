"""Docs page settings for the GitHub service.

Only values that differ per service belong here. Rendering and routes live in
``routes/docs_shared.py``, which is byte-identical in every stats API repository.
"""

from core.cache_control import BROWSER_MAX_AGE_SECONDS, CDN_MAX_AGE_SECONDS
from core.config import cache_rate_limit_settings as limits
from routes.docs_shared import (
    THEME,
    Endpoint,
    Limits,
    Param,
    Site,
    build_docs_router,
    heatmap_params,
    render_landing,
)
from services.stats_svg import SVG_CACHE_SECONDS

EXCLUDE = Param(
    "exclude",
    "string",
    "Comma-separated languages to leave out. It replaces the default list, which is Markdown, JSON, YAML and XML.",
)
EXCLUDED = Param(
    "excluded",
    "string, repeatable",
    "Older form of `exclude` with one language per parameter. It wins when both are set.",
    playground=False,
)
ATTRIBUTED = Param(
    "attributed",
    "boolean",
    "`true` counts only lines the user wrote. `false` counts whole repositories.",
    default=True,
)
INCLUDE_FORKS = Param("include_forks", "boolean", "`true` includes the user's own commits in forks.", default=True)

# Real responses from 26 December 2026, with long lists cut short.
EXAMPLES = {
    "/{username}": {
        "status": "success",
        "message": "retrieved",
        "platform": "github",
        "username": "torvalds",
        "cached": False,
        "data": {"totalSolved": 39805, "totalActiveDays": 5292},
    },
    "/{username}/profile": {
        "status": "success",
        "message": "retrieved",
        "platform": "github",
        "username": "torvalds",
        "cached": False,
        "data": {
            "displayName": "Linus Torvalds",
            "username": "torvalds",
            "avatar": "https://avatars.githubusercontent.com/u/1024025?v=4",
            "country": "Portland, OR",
            "countryFlag": None,
            "institution": None,
            "company": "Linux Foundation",
            "bio": None,
            "websites": [],
            "social": {"github": "https://github.com/torvalds", "twitter": None, "linkedin": None},
            "verified": False,
        },
    },
    "/{username}/stats": {
        "status": "success",
        "message": "retrieved",
        "platform": "github",
        "username": "torvalds",
        "cached": False,
        "data": {
            "totalSolved": 39805,
            "totalQuestions": None,
            "acceptanceRate": None,
            "byDifficulty": {"commits": 39805},
            "topicAnalysis": [],
        },
    },
    "/{username}/heatmap": {
        "status": "success",
        "message": "retrieved",
        "platform": "github",
        "username": "torvalds",
        "cached": False,
        "data": {
            "totalSubmissions": 39805,
            "totalActiveDays": 5292,
            "currentStreak": 68,
            "longestStreak": 104,
            "maxDailySubmissions": 81,
            "firstActiveDate": "2011-01-02",
            "lastActiveDate": "2026-12-24",
            "dailyContributions": [{"date": "2011-01-02", "count": 3, "level": 1}],
            "yearlyContributions": [{"year": 2011, "totalSubmissions": 2087, "activeDays": 311}],
            "availableYears": [2026, 2025, 2024],
            "view": "all",
            "year": None,
            "startDate": "2011-01-02",
            "endDate": "2026-12-24",
        },
    },
    "/{username}/badges": {
        "status": "success",
        "message": "retrieved",
        "platform": "github",
        "username": "torvalds",
        "cached": False,
        "data": {
            "count": 5,
            "active": {
                "id": "pair-extraordinaire",
                "name": "Pair Extraordinaire",
                "icon": "https://github.githubassets.com/assets/pair-extraordinaire-gold-5335a3b8ae7d.png",
                "level": "x4",
            },
            "list": [
                {
                    "id": "pair-extraordinaire",
                    "name": "Pair Extraordinaire",
                    "icon": "https://github.githubassets.com/assets/pair-extraordinaire-gold-5335a3b8ae7d.png",
                    "level": "x4",
                },
                {
                    "id": "mars-2020-contributor",
                    "name": "Mars 2020 Contributor",
                    "icon": "https://github.githubassets.com/assets/mars-2020-contributor-default-c9cad8495acf.png",
                    "level": None,
                },
            ],
        },
    },
    "/{username}/pinned": [
        {
            "name": "linux",
            "description": "Linux kernel source tree",
            "url": "https://github.com/torvalds/linux",
            "stars": 257836,
            "forks": 66837,
            "primary_language": "C",
            "topics": [],
        },
    ],
    "/{username}/stars": {
        "total_stars": 279034,
        "repositories": [
            {
                "name": "linux",
                "description": "Linux kernel source tree",
                "stars": 257836,
                "url": "https://github.com/torvalds/linux",
                "language": "C",
                "created_at": "2011-09-04T22:48:12Z",
                "updated_at": "2026-12-25T19:13:06Z",
                "homepage": None,
            },
        ],
    },
    "/{username}/prs": [
        {
            "repo": "makera-pcb",
            "number": 3,
            "title": "Upstream fixes for Makera Z1 and some minor other issues",
            "state": "open",
            "created_at": "2026-11-27T22:09:41Z",
            "updated_at": "2026-11-27T22:13:57Z",
            "closed_at": None,
            "merged_at": None,
            "user": "torvalds",
            "url": "https://github.com/sthamann/makera-pcb/pull/3",
            "body": "This makes the makera-pcb code work for me on my Makera Z1 Pro by not sending extraneous newline characters that makes that machine unhappy but apparently the Carvera Air doesn't mind.\n\nIt also fixes some minor geometry, preview and cutting path fixes that I noticed while using it.",
        },
    ],
    "/{username}/org-contributions": [
        {
            "org": "subsurface",
            "org_id": 3876063,
            "org_url": "https://github.com/subsurface",
            "org_avatar_url": "https://avatars.githubusercontent.com/u/3876063?v=4",
            "repos": ["libdc", "subsurface"],
        },
    ],
    "/{username}/profile-views": {"username": "torvalds", "views": 0, "incremented": False},
}

SITE = Site(
    key="github",
    name="GitHub",
    accent="#3fb950",
    origin="https://github-stats.tashif.codes",
    repo="tashifkhan/GitHub-Stats-API",
    param="username",
    handle="username",
    sample="torvalds",
    title="GitHub Stats API: commits, languages and streaks",
    description=(
        "Free REST API for GitHub users. Get commits, top languages, streaks, stars, pinned repos and "
        "contribution heatmaps as JSON, or an SVG card for a README."
    ),
    lede=(
        "Look up any GitHub user over REST. You get total commits, contribution streaks, top "
        "languages, stars, pinned repositories, pull requests and a full contribution heatmap."
    ),
    about=(
        "The data comes from GitHub's own APIs. The service holds the GitHub token, so you can call "
        "it from a browser without one. Language totals count the lines the user wrote, not whole "
        "repositories."
    ),
    quickstart="/{username}/profile",
    platform_owner="GitHub",
    card_shows="total commits, stars, current and longest streak, and top languages",
    exclude_what="languages",
    examples_date="26 December 2026",
    limits=Limits(
        ip_requests=limits.rate_limit_ip_requests,
        handle_requests=limits.rate_limit_handle_requests,
        window_seconds=limits.rate_limit_window_seconds,
        unknown_ttl=limits.invalid_user_cache_ttl_seconds,
        unknown_ip_requests=limits.invalid_rate_limit_ip_requests,
        unknown_handle_requests=limits.invalid_rate_limit_handle_requests,
        unknown_window_seconds=limits.invalid_rate_limit_window_seconds,
        backoff_base=limits.rate_limit_backoff_base_seconds,
        backoff_max=limits.rate_limit_backoff_max_seconds,
        store_ttl=limits.cache_ttl_seconds,
        svg_store_ttl=SVG_CACHE_SECONDS,
        browser_ttl=BROWSER_MAX_AGE_SECONDS,
        cdn_ttl=CDN_MAX_AGE_SECONDS,
    ),
    legacy_fields=True,
    endpoints=(
        Endpoint(
            "/{username}",
            "Summary",
            "Total commits, as `totalSolved`, and active days in one response.",
            example=EXAMPLES["/{username}"],
        ),
        Endpoint(
            "/{username}/profile",
            "Profile",
            "Display name, avatar, location, company, bio, websites and social links.",
            example=EXAMPLES["/{username}/profile"],
        ),
        Endpoint(
            "/{username}/stats",
            "Commits and languages",
            (
                "Total commits and lines written per language. The language list is empty until the "
                "first measurement finishes."
            ),
            query=(EXCLUDE, EXCLUDED, ATTRIBUTED),
            example=EXAMPLES["/{username}/stats"],
        ),
        Endpoint(
            "/{username}/stats/svg",
            "SVG stats card",
            "Commits, stars, streaks and top languages drawn as an image for a README.",
            query=(THEME, EXCLUDE, EXCLUDED, ATTRIBUTED),
        ),
        Endpoint(
            "/{username}/heatmap",
            "Contribution heatmap",
            (
                "Contributions per day with a level from 0 to 4, streaks, active days and yearly "
                "totals since the account was created."
            ),
            query=heatmap_params(),
            example=EXAMPLES["/{username}/heatmap"],
        ),
        Endpoint(
            "/{username}/badges",
            "Achievements",
            "GitHub profile achievements such as Pull Shark, with their tier.",
            example=EXAMPLES["/{username}/badges"],
        ),
        Endpoint(
            "/{username}/pinned",
            "Pinned repositories",
            "Up to six pinned repositories with description, stars, forks and main language.",
            query=(Param("first", "integer", "How many to return.", default=6, minimum=1, maximum=6),),
            example=EXAMPLES["/{username}/pinned"],
            envelope=False,
        ),
        Endpoint(
            "/{username}/stars",
            "Stars received",
            "Total stars across the user's repositories, and the repositories sorted by stars.",
            example=EXAMPLES["/{username}/stars"],
            envelope=False,
        ),
        Endpoint(
            "/{username}/languages",
            "Top languages",
            (
                "Share of each language in the user's own commits. Returns 503 while the first "
                "measurement is still running."
            ),
            query=(EXCLUDE, EXCLUDED, ATTRIBUTED, INCLUDE_FORKS),
            envelope=False,
        ),
        Endpoint(
            "/{username}/repos",
            "Repository details",
            (
                "Public repositories with README, languages, topics, stars, contributors and the ten "
                "newest releases."
            ),
            query=(
                Param("full", "boolean", "`true` adds commit counts.", default=False),
                Param("attributed", "boolean", "`true` adds the user's own share of each repository.", default=True),
            ),
            envelope=False,
        ),
        Endpoint(
            "/{owner}/repos/{repo}/releases",
            "Releases of a repository",
            "One page of releases with notes and assets. Follow `releases_page.next` for more.",
            query=(
                Param("page", "integer", "Page number.", default=1, minimum=1),
                Param("per_page", "integer", "Releases per page.", default=10, minimum=1, maximum=100),
            ),
            envelope=False,
            solo="It needs a repository name.",
        ),
        Endpoint(
            "/{username}/commits",
            "Commit history",
            "Commits across the user's repositories with message, time, hash and link.",
            envelope=False,
        ),
        Endpoint(
            "/{username}/contributions",
            "Contribution calendar",
            "GitHub's raw contribution calendar for each year, next to the heatmap in `data`.",
            query=(Param("starting_year", "integer", "First year to include. Without it, the calendar starts in the year the account was created."),),
        ),
        Endpoint(
            "/{username}/contributions/breakdown",
            "Contributions by repository",
            (
                "Commits, lines added and removed, and languages the user wrote in each repository. A "
                "call can stop early and report `partial`. Call again to continue."
            ),
            query=(EXCLUDE, EXCLUDED, INCLUDE_FORKS),
            envelope=False,
            solo="It reads the changes in each commit, which can take several calls.",
        ),
        Endpoint(
            "/{username}/me/pulls",
            "Pull requests in own repositories",
            "Pull requests in repositories the user owns.",
            envelope=False,
        ),
        Endpoint(
            "/{username}/prs",
            "Pull requests to other repositories",
            (
                "Pull requests the user opened in repositories they do not own, with state and merge "
                "time."
            ),
            example=EXAMPLES["/{username}/prs"],
            envelope=False,
        ),
        Endpoint(
            "/{username}/org-contributions",
            "Organization contributions",
            "Organizations whose repositories the user contributed to, with the repository names.",
            example=EXAMPLES["/{username}/org-contributions"],
            envelope=False,
        ),
        Endpoint(
            "/{username}/star-lists",
            "Star lists",
            "The user's public star lists and the repositories in them.",
            query=(Param("include_repos", "boolean", "`true` also lists the repositories in each star list.", default=True),),
            envelope=False,
        ),
        Endpoint(
            "/{username}/profile-views",
            "Profile view counter",
            (
                "Adds one to a view counter and returns the new count. Pass `increment=false` to read "
                "it without counting. The count lives on the server that answers, so it can reset."
            ),
            query=(
                Param(
                    "increment",
                    "boolean",
                    "`false` reads the count without changing it.",
                    default=True,
                    start="false",
                ),
                Param(
                    "base",
                    "integer",
                    "Replaces the stored count with this number, for moving from another counter.",
                    playground=False,
                ),
            ),
            example=EXAMPLES["/{username}/profile-views"],
            envelope=False,
            solo="A request with `increment=true` changes the counter, so the playground starts with `false`.",
        ),
    ),
)

router = build_docs_router(SITE)
docs_router = router
docs_html_content = render_landing(SITE)
