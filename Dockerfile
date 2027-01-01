# ==============================================================================
# SONORA Production Multi-Stage Dockerfile
# ==============================================================================

# Build stage: Install build dependencies and generate wheels
FROM python:3.12-slim-bookworm AS builder

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

# Runtime stage: Minimal Debian image with FFmpeg & non-root user
FROM python:3.12-slim-bookworm AS runtime

WORKDIR /app

# Install runtime system packages: FFmpeg, curl, and gosu for step-down privileges
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    gosu \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create non-root system user and group (UID 1000, GID 1000)
RUN groupadd -r -g 1000 sonora && \
    useradd -r -u 1000 -g sonora -d /app -s /sbin/nologin sonora

# Copy installed Python packages from builder
COPY --from=builder /root/.local /home/sonora/.local
RUN chmod -R a+rX /home/sonora/.local
ENV PYTHONUSERBASE=/home/sonora/.local
ENV PATH=/home/sonora/.local/bin:$PATH
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV HOME=/tmp
ENV TMPDIR=/tmp
ENV XDG_CACHE_HOME=/tmp/.cache

# Copy entrypoint script and application source code
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

COPY --chown=sonora:sonora app/ /app/app/
COPY --chown=sonora:sonora README.md /app/README.md

# Ensure data directory exists with appropriate ownership and restricted mode
RUN mkdir -p /app/data/temp /app/data/completed && \
    chown -R sonora:sonora /app/data && \
    chmod 750 /app/data

# Expose standard FastAPI port
EXPOSE 8000

# Periodic container healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/healthz || exit 1

# Production entrypoint and command
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
