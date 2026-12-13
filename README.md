# AI Agents

This repository contains local agent projects. The first project, **Agent-1: Actions Preparer**, turns a user's request into a reviewable draft for a form, approval, or acknowledgement workflow. The initial defined workflow is a leave request. The agent prepares drafts; it does not submit forms or make approval decisions.

## Agent-1 at a glance

| Area | Implementation |
| --- | --- |
| Interface | React, TypeScript, Vite |
| API | Python, FastAPI, Pydantic |
| Local models | Ollama with Qwen3 4B Instruct and nomic-embed-text |
| Retrieval | Document ingestion, chunking, SQLite FTS5, local embeddings, vector search, and a grounded concept graph |
| Draft state | SQLite draft versions, field provenance, source passages, and event history |

The source library accepts text, Markdown, CSV, JSON, PDF, and Word files. It combines keyword, vector, and graph retrieval and shows the supporting passages in drafts. Clearly stated leave dates are extracted with rules; the local LLM handles requests that need interpretation. Keyword and graph retrieval remain available when the embedding model is offline.

## Run locally

From the repository root, start Ollama in one terminal:

```sh
OLLAMA_NO_CLOUD=1 ollama serve
```

In another terminal, install the two models once:

```sh
ollama pull qwen3:4b-instruct
ollama pull nomic-embed-text
```

Run the backend in another terminal:

```sh
cd Agent-1/backend
python3 -m venv .venv
.venv/bin/pip install -e .
APP_DEMO_MODE=1 .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run the frontend in another terminal:

```sh
cd Agent-1/frontend
npm install
npm run dev -- --host 127.0.0.1
```

Open [http://127.0.0.1:5173/](http://127.0.0.1:5173/). Python 3.11+ and Node 20+ are required. Ollama must be installed separately. See the [Agent-1 README](Agent-1/README.md) for document ingestion, API endpoints, configuration, and checks.

## Project documents

- [Agent-1 source and setup](Agent-1/README.md)
- [Architecture](Agent-1/ACTIONS_PREPARER_ARCHITECTURE.md)
- [Implementation plan](Agent-1/IMPLEMENTATION_PLAN.md)

## Current scope

Agent-1 is a localhost demo. Its actor and tenant headers are placeholders, not authentication. It has no action execution endpoint or production HR connector. The [implementation plan](Agent-1/IMPLEMENTATION_PLAN.md) tracks the work needed for verified identity, authorized business data, governed execution, and production operations.

The repository is licensed under the [MIT License](LICENSE).
