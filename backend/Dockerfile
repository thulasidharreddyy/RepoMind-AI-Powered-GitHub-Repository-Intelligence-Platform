# RepoMind backend
# Install Python dependencies in the builder so the runtime image can omit
# the compiler and build tools.

# ---- Stage 1: Build ----
FROM python:3.11-slim AS builder

WORKDIR /build

# Install build dependencies (needed to compile some Python packages)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first (layer caching — only re-install if requirements change)
COPY requirements.txt .

# Install into a prefix directory we can copy to the runtime stage
RUN pip install --no-cache-dir --prefix=/install \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    -r requirements.txt

# ---- Stage 2: Runtime ----
FROM python:3.11-slim AS runtime

WORKDIR /app

# Install only runtime system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    libgomp1 \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Copy installed packages from builder stage
COPY --from=builder /install /usr/local

# Copy application code
COPY app/ ./app/
COPY alembic/ ./alembic/
COPY alembic.ini .
COPY docker-entrypoint.sh ./docker-entrypoint.sh

# Create writable persistent-data locations and a non-root runtime user.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin repomind \
    && mkdir -p /var/lib/repomind/chroma /var/cache/repomind/models \
    && chown -R repomind:repomind /app /var/lib/repomind /var/cache/repomind \
    && chmod 755 /app/docker-entrypoint.sh
USER repomind

ENV BACKEND_HOST=0.0.0.0 \
    BACKEND_PORT=8000 \
    EMBEDDING_CACHE_DIR=/var/cache/repomind/models \
    HF_HOME=/var/cache/repomind/models/hf \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Expose the application port
EXPOSE 8000

# Health check — Docker uses this to determine container health
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import os, httpx; port = os.environ.get('PORT') or os.environ.get('BACKEND_PORT', '8000'); httpx.get(f'http://127.0.0.1:{port}/api/v1/health/ping', timeout=5).raise_for_status()"

ENTRYPOINT ["./docker-entrypoint.sh"]
