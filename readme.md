# GitHub Analytics API & Dashboard

A FastAPI-driven API and interactive dashboard for in-depth analysis of GitHub user statistics. This tool goes beyond simple data retrieval, offering a rich, interactive experience for exploring user data, including an innovative "GitHub Profile Stalker" for a comprehensive look at any user's profile.

**Live at: [github-stats.tashif.codes](https://github-stats.tashif.codes)**

## Features

- **Interactive GitHub Profile Stalker**: A user-friendly dashboard to search for any GitHub user and get a complete overview of their stats.
- **Comprehensive Statistics**: Fetch detailed data including programming language usage, contribution history, commit streaks, and total stars.
- **Data Visualizations**: Includes a beautiful line chart for contribution history and a breakdown of language usage.
- **Profile Views Tracking**: A simple endpoint to track and display profile views, similar to the popular GitHub Profile Views Counter.
- **Detailed Repository Information**: Get information on all of a user's public repositories, including READMEs, commit counts, and more.
- **RESTful API**: A well-documented API with interactive documentation (Swagger UI & ReDoc) for easy integration.

## Interactive Dashboard

The heart of this project is the interactive dashboard, which you can access at the root URL (`/`). It includes the following features:

- **GitHub Profile Stalker**: Simply enter a GitHub username to get a full breakdown of their profile.
- **Profile Overview**: Key metrics like total commits, longest streak, current streak, and total stars at a glance.
- **Top Languages**: A chart showing the user's most used programming languages.
- **Contribution Chart**: A line chart showing contribution activity over the last year.
- **Repository Details**: See top repositories, recent commits, and a list of all repositories.

## API Endpoints

### Get Complete Statistics

`GET /{username}/stats`

Fetches comprehensive statistics for a user, including language stats, contribution history, and profile views.

- **`exclude`** (query, optional): Comma-separated list of languages to exclude (preferred).
- **`excluded`** (query, optional, legacy): Repeatable query param for backwards compatibility, e.g. `?excluded=HTML&excluded=CSS`.

**Example Response:**

```json
{
    "status": "success",
    "message": "retrieved",
    "topLanguages": [{"name": "Python", "percentage": 45.0}],
    "totalCommits": 2068,
    "longestStreak": 25,
    "currentStreak": 10,
    "profile_visitors": 1234,
    "contributions": { ... }
}
```

### Get Language Statistics

`GET /{username}/languages`

- **`exclude`** (query, optional): Comma-separated list of languages to exclude (preferred).
- **`excluded`** (query, optional, legacy): Repeatable query param for backwards compatibility.
- **`attributed`** (query, optional, default `true`): Count only lines the user wrote. See [Own-commit attribution](#own-commit-attribution).
- **`include_forks`** (query, optional, default `true`): Include forks, counting only the user's commits in them.

### Get Own-Commit Contribution Breakdown

`GET /{username}/contributions/breakdown`

Per-repository view of what the user personally wrote: commits, additions,
deletions, files touched, language mix, and their share of each repo's total
additions. Also reports `coverage` and `partial` (see below).

- **`exclude`** / **`excluded`** (query, optional): Languages to omit.
- **`include_forks`** (query, optional, default `true`).

### Get Contribution History

`GET /{username}/contributions`

- **`starting_year`** (query, optional): Starting year for the contribution history.

### Get Repository Details

`GET /{username}/repos`

Returns repository-level data including:

- Decoded README content as Markdown (`readme`). Conventional `README.md`
  files come from GitHub's raw CDN; the rate-limited Contents API is used only
  as a fallback for alternate README names and casing.
- GitHub topics / tags (`topics`)
- The newest 10 releases (`releases`), with pagination metadata in
  `releases_page`. See [Releases are paginated](#releases-are-paginated).
- Release notes/body in Markdown (`releases[].body`)
- Release asset download links (`releases[].assets[].download_url`)

Example:

```json
[
  {
    "title": "RepoName",
    "languages": ["Python", "JavaScript"],
    "topics": ["fastapi", "api", "dashboard"],
    "readme": "# RepoName\n\nProject documentation in markdown.",
    "releases": [
      {
        "tag_name": "v1.2.0",
        "body": "## Changelog\n\n- Added release support",
        "url": "https://github.com/user/RepoName/releases/tag/v1.2.0",
        "assets": [
          {
            "name": "RepoName-v1.2.0.zip",
            "download_url": "https://github.com/user/RepoName/releases/download/v1.2.0/RepoName-v1.2.0.zip"
          }
        ]
      }
    ],
    "releases_page": {
      "total_count": 12,
      "page": 1,
      "per_page": 10,
      "has_more": true,
      "next": "/user/repos/RepoName/releases?page=2&per_page=10"
    }
  }
]
```

#### Releases are paginated

`releases` is only the first page, so a repo with 12 releases returns 10 here.
`releases_page` tells you whether there is more:

- `total_count`: every release the repo has (`null` if GitHub's count failed)
- `page`, `per_page`: always `1` and `10` in `/repos`
- `has_more`: `true` when a later page exists
- `next`: path of the next page on this API, or `null` on the last page

To get every release, request `next` and keep following each response's
`releases_page.next` until it is `null`. Keep the `per_page` in `next`; changing
it partway shifts page boundaries and you skip or repeat releases.

### Get Repository Releases

`GET /{owner}/repos/{repo}/releases?page=1&per_page=10`

One page of a repo's releases, newest first. `per_page` goes up to 100. The
response has `owner`, `repo`, `releases` and the same `releases_page` object as
`/repos`. A missing repo is `404`.

```json
{
  "owner": "user",
  "repo": "RepoName",
  "releases": [{ "tag_name": "v1.0.0", "body": "First release", "assets": [] }],
  "releases_page": {
    "total_count": 12,
    "page": 2,
    "per_page": 10,
    "has_more": false,
    "next": null
  }
}
```

### Get Stars Information

`GET /{username}/stars`

### Get Starred Lists

`GET /{username}/star-lists`

Optional: `?include_repos=true` to also include the repositories inside each curated list.

Example:

```json
[
	{
		"name": "AI Projects",
		"url": "https://github.com/stars/username/lists/ai-projects",
		"repositories": ["pytorch/pytorch", "huggingface/transformers"]
	}
]
```

### Get Commit History

`GET /{username}/commits`

### Get Profile Views

`GET /{username}/profile-views`

- **`increment`** (query, optional): `true` or `false`
- **`base`** (query, optional): A number to set as the base count.

## Own-commit attribution

Language percentages and the per-repo `user_*` fields describe only the commits
the requested user authored or co-authored. GitHub's resolved commit authors
identify `Co-authored-by` trailers, including private account emails. Each commit
counts once, with its full diff credited to each author. A fork counts their
patches rather than the upstream codebase, and in their own repos other
contributors' commits are ignored. Vendored paths (`node_modules`, `dist`, lockfiles, generated and
minified files) are skipped so they cannot dominate the split.

Co-author discovery scans the default branch under the request deadline. If
that scan fails or runs out of time, coverage stays partial. Redis saves its
cursor, but incomplete repository measurements do not become cached rankings.

Public language rankings read complete cached attribution. They never replace
missing authored data with whole-repository bytes. The contract is:

- `/languages` returns 503 with `language_attribution_pending` when measurement
  is incomplete. Its error includes coverage and uses `Cache-Control: no-store`.
- `/stats` keeps core metrics available and adds `languageStats.status=pending`
  when languages are unavailable. An empty list in that state is not a measured
  zero. SVG cards show `Languages pending`. Pending responses are not cached.
- Languages, stats, and SVG routes exclude Markdown, JSON, YAML and XML by
  default. Pass `exclude=` to include all languages. Exclusions ignore case.
- Percentages use authored line additions after exclusions. They are not
  current repository bytes or remaining lines of code. Whole-repository byte
  mode remains explicit through `attributed=false`.
- Percentage rounding is deterministic and totals 100.00 for a nonempty split.
  Canonical JSON and SVG preserve hundredths. Cards label percentages with `%`.
- A capped scan reports `method=sampled` on the breakdown. Language line counts
  describe the measured sample and are not extrapolated to lifetime additions.
- `/repos` includes `user_languages_complete` and `user_languages_method` so a
  missing measurement cannot be mistaken for a measured empty language list.
- `/contributions/breakdown` performs refresh work and is never response-cached.

This requires preparing complete measurements before switching production
traffic. The existing worker caps cannot finish repositories above the
per-repository commit limit. Repeated HTTP refreshes alone do not solve that.
A resumable full-history worker and publication of complete versioned snapshots
are planned before rollout. Until then, capped accounts correctly stay pending.
No worker, schedule, cache warming, or deployment is part of this local change.

The repo response's `contributors` list also includes co-authors. It returns the
top 10 accounts by authored plus co-authored commits, with each commit counted
once per account. `contributors_complete` is false while the shared authorship
scan is unfinished or unavailable. During that time, the list uses REST counts
plus known co-authored credits, and the response is not cached. Later requests
resume the scan from Redis. GitHub accounts without a resolved login are omitted.

**A cache is strongly recommended.** Without one nothing accumulates between
requests, so every request can only report the own-commit data it measured
within that request's deadline. Configure either:

- `REDIS_URL` — a `redis://` / `rediss://` URL, used in preference when set; or
- `UPSTASH_REDIS_REST_URL` + `UPSTASH_REDIS_REST_TOKEN` — what Vercel's Upstash
  integration provisions. These are used over Upstash's REST API, which also
  suits serverless better than a pooled TCP connection.

`/{username}/contributions/breakdown` reports `cache_enabled`, plus a `status`
and `message` saying why a walk stopped (`complete`, `deadline`, `rate_limited`,
`cache_disabled`) — check those first when the attributed split does not appear.

To compute attribution up front rather than waiting for it to trickle in:

```bash
python scripts/warm_attribution.py tashifkhan
```

If the deployment's cache credentials are not readable locally, warm it through
the API instead — each call measures more and caches it:

```bash
for i in $(seq 6); do curl -s https://your-api/tashifkhan/contributions/breakdown \
  | python -c 'import json,sys; d=json.load(sys.stdin); print(d["coverage"], d["status"])'; done
```

Tuning knobs (all optional, with defaults): `ATTRIBUTION_INLINE_DEADLINE` (3.5s
budget inside a request), `ATTRIBUTION_BREAKDOWN_DEADLINE` (8s),
`ATTRIBUTION_MAX_COMMITS_PER_REPO` (200), `ATTRIBUTION_MAX_COMMIT_DETAILS` (600),
`ATTRIBUTION_RATE_LIMIT_FLOOR` (500 calls kept in reserve for other endpoints),
`ATTRIBUTION_CACHE_TTL_SECONDS` (7 days).

## Local Development

To run this project locally, follow these steps:

1.  **Clone the repository:**

    ```bash
    git clone https://github.com/tashifkhan/GitHub-Stats-API.git
    cd GitHub-Stats-API
    ```

2.  **Install dependencies:**

    ```bash
    pip install -r requirements.txt
    ```

3.  **Create a `.env` file** and add your GitHub token. One token is enough;
    list several comma-separated to pool their hourly quotas:

    ```
    GITHUB_TOKEN=your_github_token_here
    # or, in preference order:
    GITHUB_TOKENS=first_token_here,second_token_here
    ```

    Each account's token has its own 5,000 requests/hour allowance; several
    PATs belonging to the same account share one. The pool uses the first
    healthy token and fails over when one is exhausted, cooling down after a
    secondary limit, or rejected. Tokens are identified in logs by an
    eight-character digest, never printed. Prefer fine-grained tokens limited
    to public repository read access; a classic token with `repo` scope can
    read private repositories too.

4.  **Run the application:**
    ```bash
    python main.py
    ```

The application will be available at `http://localhost:8989`.

## Docs pages

The service serves these pages on [github-stats.tashif.codes](https://github-stats.tashif.codes/):

- `/`: endpoints, parameters, example responses, the README card, rate limits and caching
- `/playground`: run any endpoint in the browser
- `/docs`, `/redoc` and `/openapi.json`: generated from the code, and marked `noindex`
- `/robots.txt`, `/sitemap.xml` and `/llms.txt`: for crawlers and language models

Edit the text in `routes/docs.py`. `routes/docs_shared.py`, `routes/docs_assets.py` and
`tests/test_docs_seo.py` are byte-identical in every stats API repository.

## Contributing

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add some amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## License

See [LICENSE](./LICENSE) for details.
