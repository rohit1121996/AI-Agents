from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


ActionType = Literal[
    "form.submit",
    "approval.request",
    "approval.decision",
    "ack.request",
    "ack.record",
]


class DraftRequest(BaseModel):
    action_type: ActionType
    instruction: str = Field(min_length=1, max_length=4000)
    parent_draft_id: str | None = None
    use_preferences: bool = False

    @field_validator("instruction")
    @classmethod
    def require_nonblank_instruction(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Instruction cannot be blank")
        return value


class ProposedField(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=120)
    value: str = Field(max_length=2000)
    source: Literal["user", "user_edit", "model_suggestion"] = "model_suggestion"


class Proposal(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    summary: str = Field(max_length=1000)
    fields: list[ProposedField] = Field(max_length=30)
    missing_fields: list[str] = Field(max_length=20)


class Evidence(BaseModel):
    source_id: str
    title: str
    version: int
    excerpt: str
    chunk_id: str | None = None
    section: str | None = None
    retrieval: list[str] = Field(default_factory=list)


class Draft(BaseModel):
    id: str
    parent_draft_id: str | None = None
    root_draft_id: str | None = None
    version: int = 1
    schema_version: str = "1.0"
    model_id: str = ""
    prompt_version: str = ""
    generation_method: Literal["rules", "local_llm"] = "local_llm"
    tenant_id: str
    actor_id: str
    action_type: ActionType
    instruction: str
    title: str
    summary: str
    fields: list[ProposedField]
    missing_fields: list[str]
    status: Literal["needs_input", "ready_for_review"]
    created_at: datetime
    evidence: list[Evidence] = Field(default_factory=list)


class DraftEditRequest(BaseModel):
    version: int = Field(ge=1)
    fields: list[ProposedField] = Field(min_length=1, max_length=30)


class SourceCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=20000)

    @field_validator("title", "content")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Cannot be blank")
        return value


class SourceDocument(SourceCreate):
    id: str
    version: int = 1
    created_at: datetime


class PreferenceCreate(BaseModel):
    text: str = Field(min_length=1, max_length=300)

    @field_validator("text")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Cannot be blank")
        return value


class Preference(PreferenceCreate):
    id: str
    created_at: datetime
