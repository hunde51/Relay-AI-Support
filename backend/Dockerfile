# ── Stage 1: build dependencies ───────────────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build

# System packages needed to compile some Python wheels (psycopg2-binary, cryptography, etc.)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libssl-dev \
    libffi-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install pip + build tools
RUN pip install --upgrade pip setuptools wheel

# Copy dependency manifest first so this layer is cached unless deps change
COPY pyproject.toml constraints.txt ./
COPY app/__init__.py ./app/__init__.py

# Install all runtime dependencies into a prefix we can copy to the final stage
# Exactly the tested versions
RUN pip install --prefix=/install --no-cache-dir --retries 10 --timeout 60 -c constraints.txt -e .

# ── Stage 2: runtime image ─────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

WORKDIR /app

# curl is needed for the Docker healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy installed Python packages from builder
COPY --from=builder /install /usr/local

# Copy the full application source
COPY . .

# Non-root user for security. The folders that volumes are mounted on must exist and belong to it.
RUN mkdir -p /app/uploads /app/celerybeat \
    && addgroup --system app && adduser --system --ingroup app app \
    && chown -R app:app /app
USER app

# Expose the application port
EXPOSE 8000

# Default: run Alembic migrations, then start uvicorn.
# The celery_worker service overrides this CMD in docker-compose.yml.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2"]
