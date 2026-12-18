# Job Agent: all code and logic in the container; Chrome stays on your PC ("Job Agent Chrome"), driven over CDP
# (tech-design 18). Build: docker compose build   Run: docker compose up -d   UI: http://localhost:8765
# The React web app (web-ui/, docs/workflow/14-ui-redesign-plan.md): built here with Node, copied into the Python image.
# Node is only in this build stage, never in the final image.
FROM node:24-slim AS web
WORKDIR /web-ui
COPY web-ui/package.json web-ui/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY web-ui/ ./
RUN npm run build -- --outDir /spa

FROM python:3.14-slim

# libatomic1: Playwright's Node driver needs it. tzdata: the daily run time follows TZ.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 tzdata \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "uv==0.13.13"

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/app/data/cache/huggingface \
    JOBAGENT_CDP_URL=http://host.docker.internal:9222

WORKDIR /app

# Extras: ui (web pages), otel (Grafana), embeddings (local answer search; CPU-only PyTorch on Linux).
ARG EXTRAS="--extra ui --extra otel --extra embeddings"

# Dependencies first (cached until uv.lock changes); uv's download cache stays outside the image (cache mount).
# Playwright is the library only: no browsers in the image.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project $EXTRAS

COPY src ./src
COPY --from=web /spa ./src/jobagent/web/spa
COPY observability ./observability
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev $EXTRAS

# Non-root. Only /app/data is mounted (docker-compose.yml): your data, settings.toml and the model cache.
RUN useradd --create-home --uid 10001 jobagent \
 && mkdir -p /app/data \
 && chown -R jobagent:jobagent /app/data
USER jobagent

EXPOSE 8765 5000
CMD ["jobagent", "ui", "--host", "0.0.0.0", "--port", "8765"]
