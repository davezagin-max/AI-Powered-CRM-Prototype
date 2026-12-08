#!/usr/bin/env bash
# Start the Landen prototype on http://localhost:8000
# Optional: export GEMINI_API_KEY=... to use Gemini 2.5 Flash instead of the offline stand-in extractor.
set -e
cd "$(dirname "$0")"
python3 -m pip install -q -r requirements.txt -r requirements-dev.txt
exec python3 -m uvicorn app.main:app --port "${PORT:-8000}"
