import os
import logging
import time
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from uuid import uuid4
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .models import Draft, DraftEditRequest, DraftRequest, Evidence, Preference, PreferenceCreate, Proposal, SourceCreate, SourceDocument
from .leave_parser import exact_leave_proposal
from .ingest import MAX_FILE_BYTES, read_source_bytes
from .preparer import MODEL, PROMPT_VERSION, guard_proposal, merge_follow_up, model_status, prepare
from .rag import EMBED_MODEL, embedding_ready, graph_for_source, index_stats
from .registry import action_definition, validate_action
from .store import delete_preference, delete_source, get_draft, get_source, init_db, list_events, list_preferences, list_sources, list_versions, reindex_source, retrieve_sources, save_draft, save_preference, save_source


if os.getenv("APP_DEMO_MODE") != "1":
    raise RuntimeError("This prototype requires APP_DEMO_MODE=1 and local-only access")

app = FastAPI(title="Actions Preparer", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-Demo-Actor", "X-Demo-Tenant"],
)
init_db()
logger = logging.getLogger("actions_preparer")
rate_lock = Lock()
prepare_times: dict[tuple[str, str], deque[float]] = {}


@app.middleware("http")
async def local_only(request: Request, call_next):
    if request.client and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
        return JSONResponse(status_code=403, content={"detail": "Local demo access only"})
    return await call_next(request)


def check_prepare_rate(tenant_id: str, actor_id: str) -> None:
    now = time.monotonic()
    with rate_lock:
        times = prepare_times.setdefault((tenant_id, actor_id), deque())
        while times and now - times[0] > 60:
            times.popleft()
        if len(times) >= 20:
            raise HTTPException(status_code=429, detail="Too many drafts. Try again in a minute.")
        times.append(now)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/status")
def status() -> dict[str, str | bool]:
    return {**model_status(), "embedding_ready": embedding_ready(), "embedding_model": EMBED_MODEL, "demo_mode": True}


@app.post("/drafts", response_model=Draft)
def create_draft(
    request: DraftRequest,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> Draft:
    check_prepare_rate(x_demo_tenant, x_demo_actor)
    started = time.monotonic()
    parent = None
    context = None
    if request.parent_draft_id:
        parent = get_draft(request.parent_draft_id, x_demo_tenant, x_demo_actor)
        if parent is None:
            raise HTTPException(status_code=404, detail="Previous draft not found")
        if parent.action_type != request.action_type:
            raise HTTPException(status_code=422, detail="Action type differs from previous draft")
        context = parent
        seen = {parent.id}
        while context.parent_draft_id and len(seen) < 10:
            ancestor = get_draft(context.parent_draft_id, x_demo_tenant, x_demo_actor)
            if ancestor is None or ancestor.id in seen:
                break
            seen.add(ancestor.id)
            combined = merge_follow_up(ancestor, Proposal(
                title=context.title,
                summary=context.summary,
                fields=context.fields,
                missing_fields=context.missing_fields,
            ))
            context = context.model_copy(update={"fields": combined.fields, "missing_fields": combined.missing_fields})
    evidence = retrieve_sources(f"{request.instruction} {context.title if context else ''}", x_demo_tenant, x_demo_actor)
    preferences = list_preferences(x_demo_tenant, x_demo_actor) if request.use_preferences else []
    try:
        proposal = exact_leave_proposal(request.action_type, request.instruction, context)
        generation_method = "rules" if proposal else "local_llm"
        if proposal is None:
            proposal = prepare(request.action_type, request.instruction, context, evidence, preferences)
        if context:
            proposal = merge_follow_up(context, proposal)
        proposal, schema_version = validate_action(request.action_type, request.instruction, proposal)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Draft generation failed") from exc

    previous_fields = {field.key.lower(): field for field in context.fields} if context else {}
    fields = []
    for field in proposal.fields:
        previous = previous_fields.get(field.key.lower())
        source = (
            "user" if field.value.strip() and field.value.casefold() in request.instruction.casefold()
            else previous.source if previous and previous.value == field.value
            else "model_suggestion"
        )
        fields.append(field.model_copy(update={"source": source}))

    draft_id = str(uuid4())

    draft = Draft(
        id=draft_id,
        parent_draft_id=parent.id if parent else None,
        root_draft_id=(parent.root_draft_id or parent.id) if parent else draft_id,
        version=parent.version + 1 if parent else 1,
        schema_version=schema_version,
        model_id=MODEL if generation_method == "local_llm" else "",
        prompt_version=PROMPT_VERSION if generation_method == "local_llm" else "leave-parser/1",
        generation_method=generation_method,
        tenant_id=x_demo_tenant,
        actor_id=x_demo_actor,
        action_type=request.action_type,
        instruction=request.instruction,
        title=proposal.title,
        summary=proposal.summary,
        fields=fields,
        missing_fields=proposal.missing_fields,
        status="needs_input" if proposal.missing_fields else "ready_for_review",
        created_at=datetime.now(timezone.utc),
        evidence=evidence,
    )
    try:
        save_draft(draft)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    logger.info(
        "draft prepared id=%s action=%s status=%s fields=%d missing=%d duration_ms=%d",
        draft.id, draft.action_type, draft.status, len(draft.fields), len(draft.missing_fields),
        int((time.monotonic() - started) * 1000),
    )
    return draft


@app.get("/drafts/{draft_id}", response_model=Draft)
def read_draft(
    draft_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> Draft:
    draft = get_draft(draft_id, x_demo_tenant, x_demo_actor)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return draft


@app.patch("/drafts/{draft_id}", response_model=Draft)
def edit_draft(
    draft_id: str,
    request: DraftEditRequest,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> Draft:
    previous = get_draft(draft_id, x_demo_tenant, x_demo_actor)
    if previous is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    if request.version != previous.version:
        raise HTTPException(status_code=409, detail="Draft version changed")
    originals = {field.key.lower(): field for field in previous.fields}
    edits = {field.key.lower(): field for field in request.fields}
    if len(edits) != len(request.fields) or edits.keys() != originals.keys():
        raise HTTPException(status_code=422, detail="Edit the existing fields only")
    fields = [
        original.model_copy(update={
            "value": edits[original.key.lower()].value.strip(),
            "source": "user_edit" if edits[original.key.lower()].value.strip() != original.value else original.source,
        })
        for original in previous.fields
    ]
    missing = previous.missing_fields + [field.label for field in fields if not field.value]
    proposal = guard_proposal(previous.action_type, Proposal(
        title=previous.title, summary=previous.summary, fields=fields, missing_fields=missing,
    ))
    proposal, _ = validate_action(previous.action_type, previous.instruction, proposal)
    new_draft = previous.model_copy(update={
        "id": str(uuid4()),
        "parent_draft_id": previous.id,
        "root_draft_id": previous.root_draft_id or previous.id,
        "version": previous.version + 1,
        "instruction": "Edited draft fields",
        "summary": "Updated from your field edits. Review all values before using this draft.",
        "fields": proposal.fields,
        "missing_fields": proposal.missing_fields,
        "status": "needs_input" if proposal.missing_fields else "ready_for_review",
        "created_at": datetime.now(timezone.utc),
    })
    try:
        save_draft(new_draft, kind="edited")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return new_draft


@app.get("/drafts/{draft_id}/versions", response_model=list[Draft])
def draft_versions(
    draft_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> list[Draft]:
    draft = get_draft(draft_id, x_demo_tenant, x_demo_actor)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return list_versions(draft.root_draft_id or draft.id, x_demo_tenant, x_demo_actor)


@app.get("/drafts/{draft_id}/events")
def draft_events(
    draft_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> list[dict]:
    draft = get_draft(draft_id, x_demo_tenant, x_demo_actor)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return list_events(draft.root_draft_id or draft.id, x_demo_tenant, x_demo_actor)


@app.get("/actions")
def actions() -> list[dict]:
    return [action_definition(action_type, "") for action_type in (
        "form.submit", "approval.request", "approval.decision", "ack.request", "ack.record",
    )] + [action_definition("form.submit", "leave request")]


@app.post("/sources", response_model=SourceDocument)
def create_source(
    request: SourceCreate,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> SourceDocument:
    source = SourceDocument(
        id=str(uuid4()), title=request.title, content=request.content,
        created_at=datetime.now(timezone.utc),
    )
    save_source(source, x_demo_tenant, x_demo_actor)
    return source


@app.post("/sources/upload", response_model=SourceDocument)
async def upload_source(
    request: Request,
    filename: str = Query(min_length=1, max_length=160),
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> SourceDocument:
    if request.headers.get("content-length", "").isdigit() and int(request.headers["content-length"]) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 4 MB")
    data = await request.body()
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 4 MB")
    name = Path(filename).name
    try:
        content = read_source_bytes(name, data)
        source = SourceDocument(
            id=str(uuid4()), title=name, content=content,
            created_at=datetime.now(timezone.utc),
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)[:120]) from exc
    save_source(source, x_demo_tenant, x_demo_actor)
    return source


@app.get("/sources", response_model=list[SourceDocument])
def read_sources(
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> list[SourceDocument]:
    return list_sources(x_demo_tenant, x_demo_actor)


@app.get("/search", response_model=list[Evidence])
def search_sources(
    q: str = Query(min_length=2, max_length=400),
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> list[Evidence]:
    return retrieve_sources(q, x_demo_tenant, x_demo_actor)


@app.get("/sources/{source_id}/graph")
def source_graph(
    source_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> dict:
    try:
        return graph_for_source(source_id, x_demo_tenant, x_demo_actor)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Source not found") from exc


@app.get("/sources/{source_id}/index")
def source_index(
    source_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> dict[str, int]:
    if not get_source(source_id, x_demo_tenant, x_demo_actor):
        raise HTTPException(status_code=404, detail="Source not found")
    return index_stats(source_id, x_demo_tenant, x_demo_actor)


@app.post("/sources/{source_id}/reindex")
def refresh_source_index(
    source_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> dict[str, int]:
    result = reindex_source(source_id, x_demo_tenant, x_demo_actor)
    if result is None:
        raise HTTPException(status_code=404, detail="Source not found")
    return result


@app.delete("/sources/{source_id}", status_code=204)
def remove_source(
    source_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> None:
    if not delete_source(source_id, x_demo_tenant, x_demo_actor):
        raise HTTPException(status_code=404, detail="Source not found")


@app.post("/preferences", response_model=Preference)
def create_preference(
    request: PreferenceCreate,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> Preference:
    preference = Preference(id=str(uuid4()), text=request.text, created_at=datetime.now(timezone.utc))
    try:
        save_preference(preference, x_demo_tenant, x_demo_actor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return preference


@app.get("/preferences", response_model=list[Preference])
def read_preferences(
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> list[Preference]:
    return list_preferences(x_demo_tenant, x_demo_actor)


@app.delete("/preferences/{preference_id}", status_code=204)
def remove_preference(
    preference_id: str,
    x_demo_actor: str = Header(default="local-user", max_length=80),
    x_demo_tenant: str = Header(default="local-tenant", max_length=80),
) -> None:
    if not delete_preference(preference_id, x_demo_tenant, x_demo_actor):
        raise HTTPException(status_code=404, detail="Preference not found")
