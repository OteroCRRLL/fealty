# Fealty in a container. See docs/docker.md.
#
#   docker compose up -d        (from the folder of a release: it includes shared-client.toml)
#
# Data, logs and .env live in /app/data and /app/logs (volumes): rebuilding or updating the image
# keeps them.

FROM python:3.14-slim

# uv (0.9.x). The dependencies themselves are exact: uv.lock, installed with --frozen.
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: they change less often than the code, so this layer is cached.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev \
    && useradd --create-home --uid 1000 fealty \
    && mkdir -p /app/data /app/logs \
    && chown -R fealty:fealty /app/data /app/logs

ENV PATH="/app/.venv/bin:$PATH" \
    # Listen on the container's network: Docker's port mapping decides who can reach it.
    FEALTY_SERVER__HOST=0.0.0.0 \
    # .env next to the database, so it survives new images.
    FEALTY_ENV_FILE=/app/data/.env \
    # Tells the status page how to update this copy.
    FEALTY_IN_DOCKER=1

USER fealty
VOLUME ["/app/data", "/app/logs"]
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"FEALTY_SERVER__PORT\", \"8000\")}/health', timeout=4)"

CMD ["fealty"]
