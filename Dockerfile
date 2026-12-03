# syntax=docker/dockerfile:1.7

FROM python:3.13-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first so source edits don't invalidate the dependency layer.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm AS runtime
RUN groupadd --system feedhub && useradd --system --gid feedhub --home /app feedhub
WORKDIR /app
COPY --from=build --chown=feedhub:feedhub /app/.venv /app/.venv
COPY --from=build --chown=feedhub:feedhub /app/alembic.ini /app/alembic.ini
COPY --from=build --chown=feedhub:feedhub /app/migrations /app/migrations
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER feedhub
EXPOSE 9000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:9000/health').status != 200)"]
CMD ["uvicorn", "feedhub.api.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "9000", "--proxy-headers"]
