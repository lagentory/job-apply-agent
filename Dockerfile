# Job Agent: all code and logic in the container; Chrome stays on your PC ("Job Agent Chrome"), driven over CDP
# (tech-design 18). Build: docker compose build   Run: docker compose up -d   UI: http://localhost:8765
# Three stages (docs/workflow/19-image-size-plan.md): the React web app is built with Node, the Python packages
# with uv, and the final image gets only their results. Node, uv and the build tools never reach it.

# --- 1. The React web app (web-ui/, docs/workflow/14-ui-redesign-plan.md)
FROM node:24-slim AS web
WORKDIR /web-ui
COPY web-ui/package.json web-ui/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY web-ui/ ./
RUN npm run build -- --outDir /spa

# --- 2. The Python packages, in /opt/venv
FROM python:3.14-slim AS builder

# binutils: `strip`, to drop debug symbols from the packages' compiled libraries.
RUN apt-get update \
 && apt-get install -y --no-install-recommends binutils \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "uv==0.13.13"

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app

# Extras: ui (web pages), otel (Grafana), embeddings (local answer search on ONNX Runtime); JOBAGENT_EXTRAS in
# .env (docker-compose.yml) changes them.
ARG EXTRAS="--extra ui --extra otel --extra embeddings"

# Dependencies first (cached until uv.lock changes); uv's download cache stays outside the image (cache mount).
# Playwright is the library and its driver only: no browsers in the image.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project $EXTRAS

# Smaller, same behaviour: debug symbols off the compiled libraries (not Playwright's Node driver), and the
# packages' own test suites (`tests` folders, never imported by the app) removed.
# (Libraries only: `*.so` and `*.so.N`. A file strip can't read is left as it is, never a failed build.)
RUN find /opt/venv -type f \( -name "*.so" -o -name "*.so.[0-9]*" \) -not -path "*/playwright/driver/*" \
      -exec sh -c 'strip --strip-unneeded "$@" 2>/dev/null || true' _ {} + \
 && find /opt/venv/lib -depth -type d -name tests -path "*/site-packages/*" -exec rm -rf {} +

# The app itself, installed in place (editable) so its files stay under /app, where it finds data/ and observability/.
COPY src ./src
COPY --from=web /spa ./src/jobagent/web/spa
COPY observability ./observability
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev $EXTRAS

# --- 3. The image you run
FROM python:3.14-slim

# libatomic1: Playwright's Node driver needs it. tzdata: the daily run time follows TZ.
# pip isn't needed at run time (packages are installed in the build stage), so it goes.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y -q pip \
 && rm -rf /root/.cache

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/app/data/cache/huggingface \
    JOBAGENT_CDP_URL=http://host.docker.internal:9222

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app

# Non-root. Only /app/data is mounted (docker-compose.yml): your data, settings.toml and the model cache.
RUN useradd --create-home --uid 10001 jobagent \
 && mkdir -p /app/data \
 && chown -R jobagent:jobagent /app/data
USER jobagent

EXPOSE 8765
CMD ["jobagent", "ui", "--host", "0.0.0.0", "--port", "8765"]
