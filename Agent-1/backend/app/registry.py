import re
from datetime import date, datetime

from .models import ActionType, Proposal
from .preparer import unresolved_fields


LEAVE_INTENT = re.compile(r"\b(leave|vacation|time[ -]off|pto)\b", re.IGNORECASE)
LEAVE_FIELDS = {
    "start_date": "Start date",
    "end_date": "End date",
    "reason": "Reason for leave",
}


def parsed_date(value: str, year: str | None) -> date | None:
    text = value.strip()
    if year and not re.search(r"\b\d{4}\b", text):
        text = f"{text} {year}"
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    for pattern in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def action_definition(action_type: ActionType, instruction: str, title: str = "") -> dict:
    if action_type == "form.submit" and LEAVE_INTENT.search(f"{instruction} {title}"):
        return {
            "type": action_type,
            "name": "Leave request",
            "schema_version": "leave-request/1",
            "fields": [{"key": key, "label": label, "required": True} for key, label in LEAVE_FIELDS.items()],
            "execution_available": False,
        }
    return {
        "type": action_type,
        "name": action_type.replace(".", " ").title(),
        "schema_version": "generic/1",
        "fields": [],
        "execution_available": False,
    }


def validate_action(action_type: ActionType, instruction: str, proposal: Proposal) -> tuple[Proposal, str]:
    definition = action_definition(action_type, instruction, proposal.title)
    if definition["schema_version"] != "leave-request/1":
        if action_type == "form.submit":
            missing = [field.label for field in proposal.fields if not field.value.strip()]
            if not proposal.fields:
                missing = ["Fields to include in the form"]
            return proposal.model_copy(update={"missing_fields": list(dict.fromkeys(missing))[:20]}), definition["schema_version"]
        return proposal, definition["schema_version"]
    present = {field.key.lower() for field in proposal.fields if field.value.strip()}
    date_issue = re.compile(r"^(Check (?:year in |the leave year|Start Date|End Date)|End date must be)", re.IGNORECASE)
    missing = [item for item in proposal.missing_fields if not date_issue.match(item)]
    missing += [label for key, label in LEAVE_FIELDS.items() if key not in present]
    date_fields = {field.key.lower(): field for field in proposal.fields if field.key.lower() in {"start_date", "end_date"} and field.value.strip()}
    year_field = next((field.value.strip() for field in proposal.fields if field.key.lower() == "year" and field.value.strip()), None)
    issues: list[str] = []
    if year_field and (not re.fullmatch(r"\d{4}", year_field) or not 1900 <= int(year_field) <= 2099):
        issues.append("Check the leave year")
    if date_fields and not year_field and not all(re.search(r"\b\d{4}\b", field.value) for field in date_fields.values()):
        missing.append("Year of leave dates")
    dates: dict[str, date] = {}
    for key, field in date_fields.items():
        years = [int(value) for value in re.findall(r"\b\d{4}\b", field.value)]
        if any(not 1900 <= value <= 2099 for value in years):
            issues.append(f"Check year in {field.label}")
            continue
        parsed = parsed_date(field.value, year_field)
        if parsed is None and (years or year_field):
            issues.append(f"Check {field.label}")
        elif parsed is not None:
            dates[key] = parsed
    if "start_date" in dates and "end_date" in dates and dates["end_date"] < dates["start_date"]:
        issues.append("End date must be on or after start date")
    unresolved = unresolved_fields(proposal.fields, missing)
    return proposal.model_copy(update={"missing_fields": list(dict.fromkeys(unresolved + issues))[:20]}), definition["schema_version"]
