# Actions Preparer

Local implementation of the [architecture](ACTIONS_PREPARER_ARCHITECTURE.md) and [implementation plan](IMPLEMENTATION_PLAN.md). It prepares reviewable drafts for forms, approval requests/decisions, and acknowledgement requests/responses. Leave requests have a defined local schema and date checks. It never executes actions.

The app supports:

- Deterministic extraction for clearly stated leave dates, with the local Qwen model as the interpretation fallback for ambiguous and other action requests.
- Field provenance, editable drafts, immutable versions, version history, and actor-scoped events.
- Local section-aware chunking, Ollama embeddings, SQLite keyword and vector retrieval, a grounded concept graph, passage citations, and deletion propagation.
- Optional saved drafting preferences, applied only when selected for a request.
- A 20-drafts-per-minute local preparation limit and model/prompt version metadata.

## Run locally

Install and start the local model (Ollama and the Apache 2.0 licensed [Qwen3 4B Instruct](https://ollama.com/library/qwen3:4b-instruct)):

```sh
brew install ollama
OLLAMA_NO_CLOUD=1 ollama serve
```

In another terminal, download the 2.5 GB model once:

```sh
ollama pull qwen3:4b-instruct
ollama pull nomic-embed-text
```

Backend (Python 3.11+):

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -e .
APP_DEMO_MODE=1 .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Frontend (Node 20+):

```sh
cd frontend
npm install
npm run dev
```

Open [localhost:5173](http://127.0.0.1:5173/). The backend stores drafts and the local index in `backend/data/drafts.sqlite3`. No API key is needed. `OLLAMA_MODEL` selects the generation model and defaults to `qwen3:4b-instruct`; `OLLAMA_EMBED_MODEL` selects the embedding model and defaults to `nomic-embed-text`. Both are served locally. If the embedding model is unavailable, retrieval continues with keyword and graph search. Exact leave requests can still be prepared while the generation model is offline.

The `X-Demo-Actor` and `X-Demo-Tenant` headers are local placeholders, not authentication. The API refuses to start without `APP_DEMO_MODE=1`. Do not expose this demo service to a network. Milestone 2 replaces these headers with verified identity claims.

The source library accepts pasted text or direct uploads of `.txt`, `.md`, `.csv`, `.json`, `.pdf`, and `.docx` files in the UI. It chunks by Markdown heading, PDF page, Word heading, and overlapping word windows, embeds each chunk locally, and fuses keyword, vector, and graph rankings. The graph stores document, section, chunk, and concept links plus relationships extracted from explicit sentences such as “Leave requests require manager approval.” It is a grounded local concept graph, not a general ontology. Search results and draft references show the precise source passage and retrieval methods. SQLite scans stored vectors directly, which suits the bounded local corpus; large deployments need an evaluated vector index.

To sync an in-house folder of `.txt`, `.md`, `.csv`, `.json`, `.pdf`, and `.docx` files from the backend directory:

```sh
.venv/bin/python -m app.ingest /absolute/path/to/knowledge
```

The sync accepts up to 200 files of at most 4 MB and 20,000 extracted characters each; text formats must be UTF-8. PDFs are limited to 40 pages. Scanned image-only PDFs need OCR before ingestion. It versions changed files and removes index entries for files deleted from that folder. `--tenant` and `--actor` select the local scope. The folder is never exposed as a server-side path API. Use **Reindex** in the source UI after installing the embedding model to fill vectors for sources indexed earlier. Local sources and preferences are scoped to the demo actor and tenant. The browser stores only the current draft ID to restore the visible conversation after a reload. Full drafts remain in SQLite.

Useful API endpoints: `POST /drafts`, `PATCH /drafts/{id}`, `GET /drafts/{id}/versions`, `GET /drafts/{id}/events`, `GET /actions`, `GET /search?q=...`, `GET/POST /sources`, `POST /sources/upload?filename=...` (raw file body), `GET /sources/{id}/graph`, `GET /sources/{id}/index`, `POST /sources/{id}/reindex`, `DELETE /sources/{id}`, `GET/POST /preferences`, and `DELETE /preferences/{id}`. The API has no submit, approve, or acknowledge endpoint.

## Check

```sh
cd backend && .venv/bin/python -m unittest discover -s tests
cd frontend && npm run build
```
