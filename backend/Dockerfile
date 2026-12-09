FROM python:3.13-slim

WORKDIR /app

# System dependencies (curl for healthcheck / model download; NO build-essential
# to avoid compiling heavy C++ packages from source during docker build).
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy and install LEAN deployment dependencies first (for Docker layer caching).
# requirements.deploy.txt excludes torch/transformers/sentence-transformers/
# langchain/llama-cpp-python which are imported lazily with graceful fallbacks.
COPY backend/requirements.deploy.txt ./requirements.deploy.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.deploy.txt

# Copy backend application code and data
COPY backend/app ./app
COPY backend/data ./data

# Copy root-level backend modules needed by verification.py (imported as top-level modules)
COPY backend/siddhanta_kosha_loader.py ./app/siddhanta_kosha_loader.py
COPY backend/entity_resolver.py ./app/entity_resolver.py
COPY backend/model_guardrails.py ./app/model_guardrails.py
COPY backend/gemini_grounding.py ./app/gemini_grounding.py

# Copy entrypoint script
COPY backend/docker-entrypoint.sh ./docker-entrypoint.sh
RUN chmod +x ./docker-entrypoint.sh

# Environment variables (overridden at deploy time via Render/Railway env vars)
ENV APP_ENV=production
ENV DEBUG=False
ENV HOST=0.0.0.0
ENV PORT=8000
ENV PYTHONUNBUFFERED=1
ENV MODEL_DOWNLOAD_URL=

# GGUF model is NOT baked into the image (1.7 GB > layer limits).
# Downloaded at container startup via MODEL_DOWNLOAD_URL if not present.
ENV GGUF_MODEL_PATH=/app/backend/models/AyurParam-Q4_K_M.gguf

# Expose FastAPI port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
  CMD curl -f http://localhost:8000/api/v1/health || exit 1

# Start via entrypoint (handles model download gracefully)
CMD ["./docker-entrypoint.sh"]
