FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    libmariadb-dev \
    pkg-config \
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
    /app/logs

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
