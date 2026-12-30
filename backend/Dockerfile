FROM python:3.15-slim

# Set working directory
WORKDIR /app

# Apply Debian security updates the base image does not have yet, then install system
# dependencies. Pango/HarfBuzz are runtime libraries for WeasyPrint (PDF export):
# app.main imports it at startup, so without them the backend cannot start.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    gcc \
    libc6-dev \
    g++ \
    libmariadb-dev \
    pkg-config \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz0b \
    libharfbuzz-subset0 \
    && rm -rf /var/lib/apt/lists/*

# Copy the hash-pinned lockfile (generated from requirements.in by scripts/lock-deps.sh)
COPY requirements.txt .

# Install Python dependencies; every package must match a locked sha256
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
 && pip check

# Copy application code
COPY . .

# Create necessary directories
RUN mkdir -p /app/storage/isos \
    /app/storage/cloud-init \
    /app/storage/ssh_keys \
    /app/logs \
 && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin depl0y \
 && chown -R depl0y /app/storage /app/logs

# Volumes created by an older image belong to root; fix them once with:
#   docker compose run --rm --user root --cap-add CHOWN backend chown -R depl0y /app/storage /app/logs
USER depl0y

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
