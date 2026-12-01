
# CampusCare Ops — Hostel & Campus Maintenance Dispatch Router
An accountable maintenance dispatch system that triages, validates, and routes hostel maintenance complaints using a 3-stage decision pipeline:
1. **Safety Gate** — Blocks invalid/too-short inputs and prompt-injection attempts, and flags emergency hazards (`fire`, `sparks`, `gas leak`, `water + electrical`, etc.).
2. **LLM Extractor (Gemini)** — Extracts structured fields (`block`, `room`, `asset`, `candidate_trades`, `hazard_tags`, `llm_certainty`) using Gemini, with a deterministic rule-based fallback if no API key is configured.
3. **Deterministic Router** — Computes confidence scores, enforces role-based emergency authorization (`HOSTEL_WARDEN`), ranks available technicians by trade, block proximity, and workload, and decides between `DISPATCHED`, `ESCALATED`, or `REJECTED` with a full audit trail.
## Project Structure
- `index.html` — Single-page Tailwind CSS dashboard with guided tour, complaint submission, escalation resolution, and decision trace viewer.
- `netlify/functions/api.mjs` — Serverless Netlify Function implementing all `/api/*` endpoints and Gemini API integration.
- `netlify.toml` — Netlify build and `/api/*` redirect configuration.
- `app.py` — Local FastAPI + SQLite (`hostel_ops.db`) backend.
- `test_suite.py` — 12 end-to-end test cases (standard dispatch + failure/accountability scenarios).
## Deploying to Netlify
1. Connect this repository to Netlify (or deploy via `npx netlify-cli deploy --prod`).
2. Add your Gemini API key in **Site configuration → Environment variables**:
   - Key: `GEMINI_API_KEY`
   - Value: your Gemini API key
3. Netlify will serve `index.html` and route `/api/*` requests to `netlify/functions/api.mjs`.
## Running Locally (FastAPI)
```bash
pip install fastapi uvicorn pydantic google-genai
export GEMINI_API_KEY="your-api-key"
uvicorn app:app --reload --port 8000
```
Then open `http://127.0.0.1:8000` in your browser.
Created README.md and copied it into hostel-dispatch-github (and committed it to git)
