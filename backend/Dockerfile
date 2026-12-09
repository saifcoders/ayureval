FROM python:3.13-slim

WORKDIR /app

# System dependencies for GGUF/model loading
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies first (for Docker layer caching)
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir llama-cpp-python==0.3.28

# Copy backend application code and data
COPY backend/app ./app
COPY backend/data ./data

# Copy entrypoint script
COPY backend/docker-entrypoint.sh ./docker-entrypoint.sh
RUN chmod +x ./docker-entrypoint.sh

# Environment variables (overridden at deploy time via Railway/Render env vars)
ENV APP_ENV=production
ENV DEBUG=False
ENV HOST=0.0.0.0
ENV PORT=8000
ENV PYTHONUNBUFFERED=1
ENV MODEL_DOWNLOAD_URL=

# GGUF model is NOT baked into the image (1.7 GB > GitHub/Docker layer limits).
# It is downloaded at container startup via MODEL_DOWNLOAD_URL if not present.
ENV GGUF_MODEL_PATH=/app/backend/models/AyurParam-Q4_K_M.gguf

# Expose FastAPI port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
  CMD curl -f http://localhost:8000/api/v1/health || exit 1

# Start via entrypoint (handles model download gracefully)
CMD ["./docker-entrypoint.sh"]
