#!/bin/sh
# Docker entrypoint for AyurEval backend.
# Downloads the GGUF model if missing and MODEL_DOWNLOAD_URL is set,
# then starts uvicorn.

set -e

MODEL_PATH="/app/backend/models/AyurParam-Q4_K_M.gguf"

# Ensure model directory exists
mkdir -p /app/backend/models

# Download model if missing and URL is provided
if [ ! -f "$MODEL_PATH" ]; then
    if [ -n "$MODEL_DOWNLOAD_URL" ]; then
        echo "[Entrypoint] Model not found at $MODEL_PATH. Downloading from $MODEL_DOWNLOAD_URL ..."
        curl -L --fail --retry 3 --connect-timeout 30 --max-time 600 \
            -o "$MODEL_PATH" "$MODEL_DOWNLOAD_URL"
        echo "[Entrypoint] Model download complete: $MODEL_PATH"
    else
        echo "[Entrypoint] WARNING: Model not found at $MODEL_PATH and MODEL_DOWNLOAD_URL is not set."
        echo "[Entrypoint] Backend will start but GGUF-based generation will be unavailable."
    fi
else
    echo "[Entrypoint] Model already present at $MODEL_PATH."
fi

# Start uvicorn
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
