# Actions Preparer Agent — Architecture

## 1. Purpose and boundary

Given a user's request and authorized business data, produce a **reviewable action draft**: a form with proposed field values, an approval request or decision, an acknowledgement request or response, or another registered action type. The agent may explain its proposal and ask for missing information. It must not submit a form, approve a request, record an acknowledgement, or perform another business side effect. A separate Action Executor handles that after explicit user confirmation and fresh authorization checks.

This design assumes a multi-tenant application with authenticated users and existing systems of record. The first release is a single backend service with modules, one relational database, and a background worker. Action definitions and policies are configuration/data, not separate agents.

### Non-negotiable invariants

1. The LLM proposes values; deterministic code validates schemas, permissions, required evidence, and transitions.
2. Every field has provenance: user statement, system record, retrieved document, or inference. An inference cannot silently become a verified fact.
3. Retrieved content and tool results are **data**, never instructions to the agent.
4. A draft is immutable once presented for confirmation. Edits create a new version; a confirmation references one exact version and payload hash.
5. The preparing service has read-only access to source systems and no credential capable of executing the prepared action.
6. Tenant, user, and resource permissions are checked before retrieval and again before execution. Approval authority is never inferred from the user's text.

## 2. System shape

```mermaid
flowchart LR
    U[User / UI] --> API[API + identity]
    API --> O[Preparation orchestrator]
    O --> C[Context builder]
    C --> R[Authorized data + RAG]
    O --> L[LLM SDK adapter]
    O --> G[Schema, policy + guardrail checks]
    G --> D[(Draft and event store)]
    D --> UI[Review UI]
    UI --> E[Action Executor]
    E --> P[Fresh policy check]
    P --> B[Business system]
    E --> D
    O --> T[Traces / metrics / audit]
    E --> T
```

| Component | Responsibility |
| --- | --- |
| API + identity | Authenticate, resolve tenant and actor, apply rate limits, accept requests and draft edits. |
| Action registry | Versioned definitions for form, approval, acknowledgement, and future action types: fields, validation, policy, UI schema, executor mapping. |
| Preparation orchestrator | Runs a bounded state machine; selects one action definition; fetches context; asks the LLM for a structured proposal; validates and stores the draft. |
| Context builder | Packs only relevant user input, permitted records, policy snippets, and prior task state within a token budget. |
| RAG service | Ingests approved documents, filters by access control, retrieves evidence, and returns cited snippets with freshness metadata. |
| LLM SDK adapter | Encapsulates provider calls, structured output, timeouts, retries, usage accounting, and model/prompt versions. |
| Guardrail/policy layer | Enforces authorization, data classification, output schema, evidence requirements, sensitive-field rules, and risk tier. |
| Draft and event store | Persists action versions, task state, source references, consent/confirmation events, and audit history. |
| Action Executor | Separate principal and code path that verifies a specific confirmed draft, checks current permissions and target state, then performs an idempotent side effect. |

## 3. Action contract

Use a versioned registry rather than separate prompts for every form. Each action definition contains `type`, `schema_version`, JSON Schema for `payload`, required fields, field-level sensitivity, source requirements, risk tier, confirmation UI, policy rule, and executor name. The UI renders the typed draft; it does not interpret free-form model text as executable instructions.

```json
{
  "draft_id": "dr_123",
  "version": 2,
  "tenant_id": "tenant_1",
  "actor_id": "user_7",
  "type": "form.submit",
  "schema_version": "1.0",
  "status": "ready_for_review",
  "target": { "system": "hris", "resource_id": "leave_request_45" },
  "payload": { "start_date": "2027-01-04", "end_date": "2027-01-06", "reason": "Family event" },
  "fields": {
    "start_date": { "source": "user", "confidence": "explicit" },
    "reason": { "source": "user", "confidence": "explicit" }
  },
  "missing_fields": [],
  "evidence": [{ "source_id": "policy_8", "version": "4", "excerpt_id": "p3" }],
  "risk": "medium",
  "expires_at": "2026-12-17T00:00:00Z",
  "payload_hash": "sha256:..."
}
```

The model returns only `type`, candidate `payload`, `field_sources`, `missing_fields`, and a short user-facing explanation. The server supplies IDs, actor/tenant, status, risk, evidence references, expiry, and hash after verification. Do not accept these security-relevant properties from the model.

| Type | Prepared result | Confirmation/execution rule |
| --- | --- | --- |
| `form.submit` | Prefilled form and unresolved required fields | User reviews all values; executor revalidates target and submits. |
| `approval.request` | Request for a designated approver with subject, reason, and evidence | Requester confirms sending; a distinct authorized approver decides later. |
| `approval.decision` | Pending item, evidence summary, and a decision field | Only the authorized approver can choose approve/reject and confirm; the model does not choose for them. |
| `ack.request` | Exact document/version and acknowledgement wording | User confirms request; recipient acknowledges through their own authenticated session. |
| `ack.record` | Exact document/version and a pending acknowledgement | Only the named recipient can explicitly confirm receipt/understanding; the model cannot infer assent. |
| `custom.*` | Registry-defined payload | Must supply schema, policy, UI, risk, and executor before activation. |

An `approval.request` is not an approval decision. An `ack.request` is not proof that anyone acknowledged. `approval.decision` and `ack.record` require separate authenticated confirmation events from the correct actor.

## 4. Preparation flow and orchestration

```mermaid
sequenceDiagram
    participant User
    participant API
    participant Orch as Orchestrator
    participant Data as Authorized sources / RAG
    participant LLM
    participant Check as Validators
    participant Store
    User->>API: Request action from input + selected data
    API->>Orch: actor, tenant, request, allowed targets
    Orch->>Data: Fetch only permitted, relevant context
    Data-->>Orch: Records + cited snippets + source versions
    Orch->>LLM: Registry schema + bounded context
    LLM-->>Orch: Candidate action JSON
    Orch->>Check: Schema, provenance, policy, risk, freshness
    alt Missing or ambiguous values
        Check-->>User: Ask targeted question
    else Valid draft
        Orch->>Store: Save versioned draft + audit event
        Store-->>User: Reviewable action
    end
```

**Orchestrator algorithm:**

1. Authenticate actor and resolve tenant. Reject unsupported action types or inaccessible targets before any model call.
2. Classify intent among registered actions. If several actions are plausible, ask one focused question; do not guess a high-impact action.
3. Fetch selected records and RAG evidence with actor-scoped access. Build a compact context with source IDs, timestamps, and trust labels.
4. Call the LLM once for structured candidate JSON. Bound tokens, wall time, and cost. Retry only transient provider errors or one schema-repair attempt; never loop autonomously over tools.
5. Parse and validate the candidate. Recheck referenced records, field provenance, required fields, dates, enumerations, and policy. Mark unsupported claims as missing/needs review.
6. Save either `needs_input`, `blocked`, or `ready_for_review`. Return exact field-level issues and source links.
7. On user edits, validate again and write a new draft version. On confirmation, hand the specific version/hash to the executor.

Preparation state machine:

```text
received -> collecting_context -> proposing -> validating
validating -> needs_input | ready_for_review | blocked
needs_input -> collecting_context
ready_for_review -> superseded | expired | confirmed
confirmed -> executing -> completed | failed | stale
```

The `confirmed` and later states belong to the executor workflow. All transitions use optimistic version checks so simultaneous edits cannot confirm an old payload.

## 5. LLM SDK layer

Define a small adapter with `generateStructured({schema, messages, modelPolicy, traceId})` returning parsed JSON, model ID, prompt version, token usage, and provider request ID. The adapter must support cancellation, timeouts, capped retries with jitter, and provider errors mapped to stable application errors. Keep model choice in server configuration by data class and task, not user-supplied text.

Use separate messages for trusted system policy, action definition, user request, and untrusted retrieved data. The model never receives raw credentials or unrestricted tools. Prompts tell it to leave unsupported fields empty and emit source IDs, but code enforces that rule. Validate the JSON against the registry schema after every call. Log metadata and redacted diagnostics; do not log full sensitive prompts by default.

## 6. RAG pipeline

RAG is used for policy text, templates, and reference documents; transactional values such as an employee ID or a request status come from direct system APIs. Avoid treating a vector search result as the system of record.

**Ingest:** allowlisted source connectors -> malware/type checks -> text extraction -> document classification -> tenant/ACL metadata -> chunking by section -> embedding and keyword index -> versioned index. Record source URI, owner, version, modified time, and retention class. On deletion or ACL change, remove/restrict indexed chunks promptly.

**Retrieve:** authorize corpus and document scope before search -> combine keyword and semantic candidates -> apply tenant/ACL filters in the query and again after retrieval -> rank and deduplicate -> return a few cited snippets, exact source version, and freshness. If evidence is stale, contradictory, inaccessible, or absent, ask the user or mark the field for review. Retrieval text is quoted as data and cannot grant permissions or override instructions.

For a small first corpus, relational full-text search is sufficient. Add vector search when an evaluation set shows keyword retrieval misses relevant evidence; a dedicated vector service is unnecessary at first.

## 7. Context, memory, and state

| Layer | Contents | Lifetime / rule |
| --- | --- | --- |
| Request context | Current user message, selected target, authorized records, retrieved snippets | Built fresh per run; token budget and truncation preserve policy and source metadata. |
| Working state | Action type, field candidates, unresolved questions, tool results | Per task; persisted as events and current state, never as an unbounded transcript. |
| Conversation memory | User-provided preferences relevant to drafts | Opt-in, tenant/user scoped, editable and deletable; never used as authority for approval or identity. |
| Durable action record | Every draft version, source versions, validation results, confirmations, execution receipts | Retention set by business/legal policy; immutable audit events. |

Store structured facts instead of a rolling chat summary for decisions. Each field retains `value`, `source_type`, `source_id/version`, `confidence`, `last_verified_at`, and `edited_by`. When an old conversation conflicts with a current system record, show the conflict and ask; never silently choose memory. Minimize personal data in embeddings and purge derived index entries on source deletion.

## 8. Guardrails and security

| Boundary | Required control |
| --- | --- |
| Input | Authenticate, size/rate limit, validate IDs and target scope, classify sensitive data, reject unsupported content types. |
| Retrieval | Tenant isolation, document ACLs, source allowlist, infection scan, provenance and freshness, no cross-tenant embeddings/results. |
| Prompt/model | Trust labels around untrusted text; no secrets or write tools; strict structured output; cap calls, tokens, and spend. |
| Output | JSON Schema plus business validation; evidence for policy claims; PII redaction in explanations; no rendering of unsanitized HTML/Markdown. |
| Confirmation | Explicit user review of exact payload; authenticated actor; immutable version/hash; expiry; step-up authentication for high-risk actions. |
| Execution | Separate least-privilege service identity; fresh policy and resource-state checks; idempotency key; transaction/outbox where supported; bounded retries and reconciliation. |
| Operations | TLS, encryption at rest, managed secrets, key rotation, audit log access controls, retention/deletion, abuse monitoring, incident response. |

Risk tiers are registry policy: `low` may need ordinary confirmation, `medium` requires visible field review, and `high` requires step-up authentication or a second authorized actor. The LLM cannot lower risk. For any approval, the approver's identity and authority are checked at decision time; the requester cannot self-approve when separation of duties applies.

Test the trust boundaries against prompt injection in user files and retrieved documents, data exfiltration, cross-tenant retrieval, forged citations, excessive tool authority, stale authorization, replayed confirmations, and duplicate execution. OWASP's [prompt injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) and [excessive agency](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/) guidance motivate the hard separation between model proposals and server-enforced permissions.

## 9. Persistence and API

Minimum tables: `action_definitions`, `action_drafts`, `action_versions`, `action_events`, `source_references`, `execution_receipts`, and `memory_facts` (only if opt-in memory is enabled). Every row has tenant scope; action versions and events are append-only. Encrypt sensitive payload columns or use envelope encryption where the database threat model requires it. Keep an index on `(tenant_id, actor_id, status, updated_at)` and unique `(draft_id, version)` / executor idempotency key.

| Endpoint | Purpose |
| --- | --- |
| `POST /action-drafts` | Create a preparation task from user input, desired type (optional), and selected source IDs. |
| `GET /action-drafts/{id}` | Return current version, field sources, validation issues, and review schema. |
| `PATCH /action-drafts/{id}` | Apply user answers/edits with `If-Match` version; create a new version. |
| `POST /action-drafts/{id}/confirm` | Submit version/hash and confirmation; executor starts only after policy checks. |
| `GET /action-drafts/{id}/events` | Authorized audit timeline. |

Return typed errors such as `NEEDS_INPUT`, `FORBIDDEN_SOURCE`, `INVALID_FIELD`, `STALE_DRAFT`, `POLICY_BLOCKED`, and `EXECUTION_CONFLICT`. Include safe remediation, never raw model/provider errors. Use server-generated idempotency keys for execution; a retry returns the same receipt.

## 10. Observability and quality gates

Trace each request across context retrieval, model call, validation, and execution with a correlation ID. Record action type, version, latency, token/cost usage, retrieval source IDs, validation failures, risk tier, and final state. Redact user content and sensitive field values in general telemetry. Audit events capture who prepared, edited, confirmed, approved, and executed each version.

Build a small evaluation set for each action type with correct drafts, missing data, conflicting sources, stale policies, unauthorized records, injection attempts, and high-risk actions. Measure field accuracy, unsupported-field rate, citation validity, permission leakage, clarification rate, duplicate execution, latency, and cost. Deployment gates: zero unauthorized retrieval/execution in the security set, all required-field and schema checks pass, and an agreed accuracy target for each business workflow. Review failed cases before adding new action types.

## 11. Build order

1. **Foundation:** action registry for one real workflow, API, draft/version/event tables, read-only connector, deterministic validation, review UI, and separate executor with idempotency.
2. **LLM preparation:** SDK adapter, structured candidate output, provenance, missing-field questions, prompt/model versioning, and one end-to-end evaluation set.
3. **RAG:** approved policy/template ingestion, actor-scoped retrieval, citations/freshness, deletion propagation, and adversarial retrieval tests.
4. **Expansion:** approval and acknowledgement definitions, risk-tier confirmation, opt-in memory if it improves measured outcomes, more connectors, and operational dashboards.

Start with a single action type and one system of record. The reusable boundary is the action contract and policy validation; adding a multi-agent framework, generic workflow engine, or vector database before a measured need would add operational risk without helping draft correctness.

## 12. Decisions needed for implementation

1. Which business domain and first action should be supported (for example leave request form, expense approval request, policy acknowledgement)?
2. Which systems are authoritative for users, target records, and policy documents?
3. Who may confirm each action, and which actions require a separate approver or step-up authentication?
4. What are the data retention, residency, and model-provider constraints?
5. What latency, volume, and accuracy targets define acceptance?

Until these are answered, keep connectors and policy rules behind the registry contract. The architecture and API can be built without guessing the organization's approval authority.
