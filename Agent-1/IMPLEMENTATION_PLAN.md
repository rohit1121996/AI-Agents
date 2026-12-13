# Actions Preparer — implementation plan

## Current local implementation

The first workflow is a **leave request**. The local app has a typed action registry, server-side required-field and date checks, exact leave extraction with local Qwen as a fallback for ambiguous requests, field provenance, immutable draft versions, guarded field edits, an audit timeline, and opt-in drafting preferences. Its local RAG path chunks text by heading or page, stores Ollama embeddings in SQLite, fuses keyword/vector/graph retrieval, and returns passage-level source references. A deterministic concept graph connects documents, sections, chunks, terms, and explicit sentence relationships. Folder sync versions changed text, PDF, and Word files and propagates deletion. Requests and saved data are scoped to the demo actor and tenant. The UI supports field review, edits, version history, direct document upload, local source search, graph inspection, and reload restoration of the current draft.

The local build still has **no action execution**. Its demo identity headers are not authentication. PostgreSQL, OIDC, an authoritative HR connector, a separate executor, production document ACLs, retention jobs, and operational release gates remain production integration work. The user selected local mode, so the app does not invent an HR system or approval authority. LangGraph and a dedicated vector database remain conditional on measured scale and workflow needs. The current SQLite vector scan is intentionally bounded to the local corpus.

## Stack decision

| Layer | First implementation | Why |
| --- | --- | --- |
| Review UI | React + TypeScript + Vite | Typed, small review surface for action drafts. |
| API and validation | Python + FastAPI + Pydantic | Clear request/response contracts and deterministic validation. |
| LLM | Local Ollama Python SDK with Qwen3 4B Instruct | Free local inference, Apache 2.0 model, and schema-constrained proposals. |
| Workflow | Explicit Python state transitions | Current preparation is short and bounded. Add LangGraph when a workflow needs durable interrupts, branching, or resumable multi-step jobs. |
| Local storage | SQLite | Makes the first slice runnable without infrastructure. |
| Production storage | PostgreSQL | Tenant-scoped draft versions, events, source references, and execution receipts. |
| Retrieval | Local SQLite FTS5, Ollama embeddings, and a grounded concept graph | Passage-level hybrid search without a hosted service. Evaluate pgvector for a larger authenticated deployment. |
| Execution | Separate service principal and endpoint | No execution capability in the preparer process. |

LangGraph's [durable execution and human input model](https://docs.langchain.com/oss/python/langgraph/overview) fits later workflows that pause for a person or coordinate several tools. [pgvector](https://github.com/pgvector/pgvector) keeps semantic retrieval in PostgreSQL if it becomes useful. Vite's [React TypeScript template](https://vite.dev/guide/) and FastAPI's [Pydantic request models](https://fastapi.tiangolo.com/tutorial/body/) support this first slice.

## Milestone 1 — runnable draft preparation (complete locally)

- React screen accepts a request and an action type, and shows the generated draft, missing information, and field values.
- FastAPI endpoint calls the LLM for a typed proposal, applies server-side guardrails, stores the draft in SQLite, and returns it.
- Approval decisions and acknowledgements are always left for the authorized human to choose explicitly.
- Local demo identity is visibly limited to development. There is no submit/approve/acknowledge endpoint.
- One automated check covers a valid draft and the protected decision fields.

**Done when:** backend tests pass, frontend builds, and the installed local model can produce and display a draft. If Ollama or the model is missing, the UI explains the setup rather than inventing a result.

## Milestone 2 — one real business workflow (local leave request slice complete; production integration pending)

Choose one target, such as a leave request form, and specify its exact fields, allowed values, required evidence, authorization rule, and source system. Add OIDC authentication, tenant/actor claims, a read-only connector, versioned action registry, field-level provenance, and a review UI generated from the action schema. Store immutable draft versions and events in PostgreSQL. Include conflict and stale-source handling.

**Done when:** users can prepare and edit a specific action from authorized data; cross-tenant tests fail closed; every field has provenance; draft versions cannot be overwritten.

## Milestone 3 — governed execution (pending a real target system and identity provider)

Create a separate executor with a narrower service identity. Confirmation contains draft ID, version, and payload hash. Recheck actor permissions, target state, policy version, and expiry; use idempotency keys and execution receipts. Approval requests and approval decisions remain different action definitions, as do acknowledgement requests and recorded acknowledgements.

**Done when:** a stale or changed draft cannot execute, unauthorized actors cannot confirm it, and retries cannot duplicate a side effect.

## Milestone 4 — RAG and memory (local chunking, embeddings, hybrid retrieval, graph, and opt-in preferences complete; production ACLs and evaluation pending)

Ingest allowlisted policy/template documents with tenant and document ACLs, versions, deletion propagation, and citations. Begin with PostgreSQL full-text retrieval. Add embeddings and pgvector only if an evaluation set shows a meaningful gain. Add opt-in, editable user preference memory only if it improves drafting; never use memory as authorization evidence.

**Done when:** retrieved claims cite current accessible sources, revoked documents disappear from results, and adversarial document text cannot change the agent's permissions.

## Milestone 5 — operations and scale (local limits and tests in place; production gates pending)

Add model/prompt versioning, tracing with redaction, cost and latency limits, quality evaluation per action type, rate limits, retention jobs, and incident procedures. Introduce LangGraph with a persistent checkpointer only for workflows that need resumable branching or human interrupts; keep authorization outside graph/model state.

**Done when:** release gates cover field accuracy, unsupported claims, injection, unauthorized retrieval/execution, duplicate execution, latency, and cost.

## Decisions required before Milestone 2

1. First action and its exact form/decision schema.
2. Source system and policy/document repository.
3. Identity provider, tenant model, and approval authority.
4. Model provider, data residency, and retention requirements.
5. Acceptance targets for accuracy, latency, and volume.

These decisions do not block Milestone 1. They determine the concrete connector and policies for the first production workflow.
