# feedhub

feedhub is the backend for a feed reader. It polls RSS 2.0, RSS 1.0 (RDF), Atom 1.0 and
JSON Feed sources in the background, cleans up and deduplicates the entries, and serves a JSON
API for reading them. Users get subscriptions, folders, tags, read/starred state, OPML
import/export and full-text search.

It is a FastAPI app on Postgres and Redis. Admin tasks have a typer CLI.

## Architecture

```
            ┌──────────────┐        ┌──────────────────────────────┐
 clients ──▶│  FastAPI app │──SQL──▶│ Postgres                     │
            │  (uvicorn)   │        │ users, feeds, subscriptions, │
            └──────┬───────┘        │ folders, tags, entries       │
                   │ enqueue        │ (tsvector + GIN), states     │
                   ▼                └──────────────▲───────────────┘
            ┌──────────────┐  claim        ┌───────┴────────┐
            │ Redis queue  │──────────────▶│ worker         │──HTTP──▶ publishers
            │ pending /    │◀──────────────│ scheduler +    │  (conditional GET)
            │ processing   │  due feeds    │ N consumers    │
            └──────────────┘               └────────────────┘
```

| Module | What it does |
|--------|--------------|
| `feedhub.api` | App factory, dependencies (JWT auth, sessions), routers: auth, folders, tags, subscriptions, entries, search, OPML, admin, health |
| `feedhub.services` | Business logic shared by the API and CLI: `users`, `library` (subscriptions, folders, tags), `entries` (listing, keyset pagination, search, read state), `ingest` (upsert and dedup), `opml_io`, `discovery` (finds the feed from a homepage) |
| `feedhub.parsing` | Format detection plus RSS/RDF, Atom and JSON Feed parsers, all returning one `ParsedFeed` model. Dates are parsed leniently. XML is loaded through `defusedxml` |
| `feedhub.sanitize` | HTML allow-list sanitizer (`nh3`). Makes relative URLs absolute, drops tracking pixels, extracts plain text and excerpts |
| `feedhub.fetcher` | `http` (conditional GET, manual redirect handling, size cap), `backoff`, `refresh` (fetch one feed and record the result), `queue` (reliable Redis queue with per-feed locks), `scheduler`, `worker` |
| `feedhub.opml` | OPML 1.0/2.0 reader and writer |
| `feedhub.cli` | `feedhub create-user / refresh-feed / import-opml / export-opml / prune / worker / serve` |
| `migrations/` | Alembic migrations (async env) |

Key behaviours:

- **Feeds are shared.** Each normalized URL maps to one `feeds` row, and every user's
  subscription points at it. Read and star state is stored per user in `entry_states`. No row
  means unread.
- **Polling.** The scheduler runs on whichever worker holds a Redis leader key. It picks due,
  active feeds that have subscribers (`SELECT … FOR UPDATE SKIP LOCKED`), gives each a lease
  and enqueues them. Consumers claim work with `BLMOVE` into a processing list and take a
  per-feed lock. If a worker dies, its claims go back on the queue at the next startup.
- **Backoff.** A successful poll comes back after `max(poll interval, RSS <ttl>)` with ±10%
  jitter. Each consecutive error doubles the delay, up to a cap. `Retry-After` is honoured.
  `410 Gone` disables the feed, and so does reaching `max_errors_before_disable`. A permanent
  redirect (every hop is 301/308) updates the feed URL.
- **Conditional GET.** Each request sends the stored `ETag` and `Last-Modified`. A 304 only
  reschedules the feed.
- **Dedup.** An entry's identity is a sha256 of its guid, falling back to the link, then
  title+date, then the content. Rows are upserted on `(feed_id, guid_hash)`, and a row is
  rewritten only when its content hash changes.
- **Search.** `entries.search_vector` is a stored generated `tsvector`: the title with weight
  A, the text with weight B, under a GIN index. Queries use `websearch_to_tsquery`, so quoted
  phrases, `-term` and `or` all work. Snippets come from `ts_headline`, are escaped, and are
  returned with `<mark>` highlights.
- **Safety.** Entry HTML is sanitized before it is stored. Feed URLs and redirect targets that
  point at private or loopback addresses are refused unless `FEEDHUB_ALLOW_PRIVATE_NETWORKS=true`.

### API overview

Interactive docs are served at `/docs` while the app is running.

| Method | Path | |
|--------|------|-|
| POST | `/auth/register`, `/auth/token` | create an account; OAuth2 password flow returns a JWT |
| GET/POST | `/me`, `/me/password` | current user; change password |
| GET/POST/PATCH/DELETE | `/folders`, `/folders/{id}` | folders |
| GET/PATCH/DELETE | `/tags`, `/tags/{id}` | tags (created implicitly via subscriptions) |
| GET/POST/PATCH/DELETE | `/subscriptions`, `/subscriptions/{id}` | subscribe (with feed discovery), rename, move, tag |
| POST | `/subscriptions/{id}/refresh` | queue an immediate fetch |
| GET | `/entries` | filters: `status` (all/unread/read/starred), `subscription_id`, `feed_id`, `folder_id`, `tag`, `since`, `until`, `q`, `order`; keyset `cursor` + `limit` |
| GET/PATCH | `/entries/{id}` | read / star |
| POST | `/entries/mark-read` | bulk by ids, subscription, folder or `all`, optionally `before` |
| GET | `/entries/counts`, `/search` | unread/starred totals; ranked full-text search |
| POST/GET | `/opml/import`, `/opml/export` | OPML |
| GET/POST | `/admin/feeds`, `/admin/feeds/{id}/enable` | feed health (admins only) |
| GET | `/health` | DB + Redis check (503 when degraded) |

### Configuration

All settings are environment variables with the `FEEDHUB_` prefix (see `src/feedhub/config.py`).
The ones you are most likely to set:

| Variable | Default |
|----------|---------|
| `FEEDHUB_DATABASE_URL` | `postgresql+asyncpg://feedhub:feedhub@localhost:5435/feedhub` |
| `FEEDHUB_REDIS_URL` | `redis://localhost:6380/0` |
| `FEEDHUB_JWT_SECRET` | dev-only placeholder, **must** be set in production (≥32 chars) |
| `FEEDHUB_ALLOW_REGISTRATION` | `true` |
| `FEEDHUB_POLL_INTERVAL_SECONDS` | `1800` |
| `FEEDHUB_WORKER_CONCURRENCY` | `8` |
| `FEEDHUB_ALLOW_PRIVATE_NETWORKS` | `false` |

Tests read `FEEDHUB_TEST_DATABASE_URL`, which defaults to
`…@localhost:5435/feedhub_test`. The test suite creates that database if it is missing.
`FEEDHUB_TEST_REDIS_URL` defaults to `redis://localhost:6380/15`, and the tests flush that
database.

## Development

Requirements:

- [uv](https://docs.astral.sh/uv/) 0.13+. uv installs Python 3.13 itself, from `.python-version`.
- Docker with Compose, for Postgres 17 and Redis 7.

Dev services are bound to host ports **5435** (Postgres) and **6380** (Redis). The API runs on
**9000**.

### Setup

```sh
uv sync --locked                          # create .venv with app + dev dependencies
docker compose up -d --wait postgres redis
uv run alembic upgrade head               # migrate the dev database
```

### Checks

| Step | Command | Needs |
|------|---------|-------|
| Lint | `uv run ruff check .` | none |
| Format check | `uv run ruff format --check .` | none |
| Typecheck | `uv run mypy` (strict, covers `src`, `tests`, `migrations`) | none |
| Unit tests | `uv run pytest tests/unit` | none (HTTP is mocked with respx) |
| API tests | `uv run pytest tests/api` | Postgres |
| Integration tests | `uv run pytest tests/integration` | Postgres + Redis |
| All tests + coverage gate (90%) | `uv run pytest --cov --cov-report=term --cov-report=xml` | Postgres + Redis |
| Migration drift check | `uv run alembic check` | Postgres (after `alembic upgrade head`) |
| Build wheel/sdist | `uv build` | none |
| Build image | `docker build -t py-feedhub .` | Docker |

The API and integration suites run real migrations against `feedhub_test` and truncate the
tables before each test. Outbound HTTP is never real: it is mocked with `respx`.

### Running locally

```sh
uv run feedhub create-user you@example.com --admin   # prompts for a password
uv run feedhub serve --port 9000                      # API on http://127.0.0.1:9000/docs
uv run feedhub worker                                 # scheduler + fetchers
uv run feedhub import-opml you@example.com subscriptions.opml
uv run feedhub refresh-feed https://example.com/feed.xml
```

To run the whole stack in containers instead:

```sh
docker compose --profile app up --build
```

That command runs the migrations first, then starts the API on port 9000 and the worker.

## License

MIT, see [LICENSE](LICENSE).
