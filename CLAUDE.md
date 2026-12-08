# Landen prototype: notes for Claude Code

FastAPI + SQLite + vanilla JS. See README.md for the demo script and the mapping to the course documents.

- Run: `./run.sh` (http://localhost:8000). Test: `python3 -m pytest -q`. Reset data: `POST /api/reset` or the header button.
- DB path: `LANDEN_DB` env var, default `data/landen.db`. Tests use a temp DB.
- Extractor: `GEMINI_API_KEY` set -> `GeminiExtractor`, otherwise the offline `MockExtractor`. Both return the same field shape; `rules.py` runs after either one.
- Every extracted value must carry a `source` that appears verbatim in the founder's (redacted) answers. Do not remove that check.
- Founder names and contact details must never reach an extractor. `tests/test_landen.py::test_llm_request_never_contains_founder_identity` guards this.
- Evaluation labels live in `app/seed.py` (`gold`). Keep them as what a careful person would enter, never as what the extractor outputs.
- Sample data is synthetic. Do not present the mock extractor's accuracy as a result for the proposed model.
