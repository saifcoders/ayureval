#!/bin/sh
# Docker entrypoint for AyurEval backend.
# Downloads the GGUF model if missing and MODEL_DOWNLOAD_URL is set,
# then starts uvicorn. All model/download steps are non-fatal: if they
# fail, uvicorn still starts (GGUF/LLM features simply fall back).

# Ensure we are in the application root so `uvicorn app.main:app` resolves.
cd /app

MODEL_PATH="/app/backend/models/AyurParam-Q4_K_M.gguf"

# Ensure model directory exists
mkdir -p /app/backend/models

# Download model if missing and URL is provided (non-fatal if it fails)
if [ ! -f "$MODEL_PATH" ]; then
    if [ -n "$MODEL_DOWNLOAD_URL" ]; then
        echo "[Entrypoint] Model not found at $MODEL_PATH. Downloading from $MODEL_DOWNLOAD_URL ..."
        curl -L --fail --retry 3 --connect-timeout 30 --max-time 600 \
            -o "$MODEL_PATH" "$MODEL_DOWNLOAD_URL" 2>&1 || {
            echo "[Entrypoint] WARNING: Model download failed. Continuing without GGUF model."
        }
        if [ -f "$MODEL_PATH" ]; then
            echo "[Entrypoint] Model download complete: $MODEL_PATH"
        fi
    else
        echo "[Entrypoint] WARNING: Model not found at $MODEL_PATH and MODEL_DOWNLOAD_URL is not set."
        echo "[Entrypoint] Backend will start but GGUF-based generation will be unavailable."
    fi
else
    echo "[Entrypoint] Model already present at $MODEL_PATH."
fi

# Quick sanity check: ensure the FastAPI app can be imported before
# handing off to uvicorn (surfaces import errors in container logs).
echo "[Entrypoint] Verifying Python imports..."
python -c "import app.main; print('[Entrypoint] app.main imported successfully')" 2>&1 || {
    echo "[Entrypoint] ERROR: Failed to import app.main. Check logs above."
    exit 1
}

# Start uvicorn (replace this shell process)
echo "[Entrypoint] Starting uvicorn on 0.0.0.0:${PORT:-8000} ..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
