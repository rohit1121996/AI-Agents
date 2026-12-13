"""High-confidence leave extraction; ambiguous wording goes to the local model."""

import re

from .models import ActionType, Draft, Proposal, ProposedField
from .registry import action_definition, parsed_date


DATE = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+20\d{2})\b",
    re.IGNORECASE,
)
REASON = re.compile(r"^(?:for|because of|due to)\s+(.+?)[.!?]*$", re.IGNORECASE)


def exact_leave_proposal(action_type: ActionType, instruction: str, previous: Draft | None = None) -> Proposal | None:
    if action_definition(action_type, instruction, previous.title if previous else "")["schema_version"] != "leave-request/1":
        return None
    matches = list(DATE.finditer(instruction))
    if len(matches) != 2 or not all(parsed_date(match.group(), None) for match in matches):
        return None
    between = instruction[matches[0].end():matches[1].start()].strip().lower()
    if between not in {"to", "through", "until", "-", "–", "—"}:
        return None
    tail = instruction[matches[1].end():].strip()
    reason_match = REASON.fullmatch(tail)
    reason = reason_match.group(1).strip() if reason_match else ""
    if not reason:
        return None
    fields = [
        ProposedField(key="start_date", label="Start Date", value=matches[0].group(), source="user"),
        ProposedField(key="end_date", label="End Date", value=matches[1].group(), source="user"),
        ProposedField(key="reason", label="Reason for Leave", value=reason, source="user"),
    ]
    return Proposal(
        title="Leave request",
        summary="A leave request draft from the dates and reason in your message. Review each value before using it.",
        fields=fields,
        missing_fields=[],
    )
