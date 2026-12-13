import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app.models import Draft, Proposal, ProposedField
from app.preparer import guard_proposal, merge_follow_up, prepare, unresolved_fields


class GuardProposalTests(unittest.TestCase):
    def test_protects_human_decisions(self) -> None:
        proposal = Proposal(
            title="Review access",
            summary="Access request",
            fields=[
                ProposedField(key="decision", label="Decision", value="approve"),
                ProposedField(key="request_id", label="Request", value="42"),
            ],
            missing_fields=[],
        )
        approval = guard_proposal("approval.decision", proposal)
        self.assertEqual([field.key for field in approval.fields], ["request_id"])
        self.assertIn("authorized approver", approval.missing_fields[0])

        unsafe = guard_proposal("approval.decision", proposal.model_copy(update={
            "title": "Approved laptop",
            "summary": "The request is approved.",
            "fields": [ProposedField(key="action", label="Action", value="approve")],
        }))
        self.assertEqual(unsafe.title, "Approval decision draft")
        self.assertNotIn("approved", unsafe.summary.lower())
        self.assertEqual(unsafe.fields, [])

        ack = guard_proposal(
            "ack.record",
            proposal.model_copy(update={"fields": [ProposedField(key="acknowledged", label="Ack", value="yes")]}),
        )
        self.assertEqual(ack.fields, [])
        self.assertIn("named recipient", ack.missing_fields[0])

    def test_deduplicates_fields(self) -> None:
        proposal = Proposal(
            title="Leave form",
            summary="Draft",
            fields=[
                ProposedField(key="Date", label="Date", value="Monday"),
                ProposedField(key="date", label="Date", value="Tuesday"),
                ProposedField(key="action_type", label="Action Type", value="form.submit"),
            ],
            missing_fields=[],
        )
        self.assertEqual([field.key for field in guard_proposal("form.submit", proposal).fields], ["Date"])

    def test_filled_field_is_not_still_needed(self) -> None:
        proposal = Proposal(
            title="Leave request", summary="Draft",
            fields=[ProposedField(key="reason", label="Reason for Leave", value="Family event")],
            missing_fields=["reason", "start date"],
        )
        self.assertEqual(guard_proposal("form.submit", proposal).missing_fields, ["start date"])

        broad_label = proposal.model_copy(update={
            "fields": [ProposedField(key="start_date", label="Date", value="4 January")],
            "missing_fields": ["End Date"],
        })
        self.assertEqual(guard_proposal("form.submit", broad_label).missing_fields, ["End Date"])
        self.assertEqual(unresolved_fields(
            [ProposedField(key="end_date", label="End Date", value="6 January 1027")],
            ["Check year in End Date"],
        ), ["Check year in End Date"])

    def test_local_model_response_is_schema_validated(self) -> None:
        proposal = Proposal(
            title="Leave form",
            summary="Draft",
            fields=[ProposedField(key="date", label="Date", value="Monday")],
            missing_fields=[],
        )
        response = SimpleNamespace(message=SimpleNamespace(content=proposal.model_dump_json()))
        with patch("app.preparer.model_status", return_value={"runtime_ready": True, "llm_ready": True}), patch("app.preparer.Client") as client:
            client.return_value.chat.return_value = response
            result = prepare("form.submit", "Prepare a leave form")
        self.assertEqual(result.title, "Leave form")
        self.assertEqual(client.return_value.chat.call_args.kwargs["format"], Proposal.model_json_schema())

    def test_short_follow_up_keeps_previous_fields(self) -> None:
        previous = Draft(
            id="draft-1", tenant_id="t", actor_id="u", action_type="form.submit",
            instruction="Leave from 4 to 6 January for a family event",
            title="Leave request", summary="Draft",
            fields=[
                ProposedField(key="start_date", label="Start Date", value="4 January"),
                ProposedField(key="end_date", label="End Date", value="6 January"),
                ProposedField(key="reason", label="Reason for Leave", value="Family event"),
            ],
            missing_fields=["Year of leave dates"], status="needs_input",
            created_at=datetime.now(timezone.utc),
        )
        follow_up = Proposal(
            title="Leave request in 2027", summary="Dates missing",
            fields=[ProposedField(key="year", label="Year", value="2027")],
            missing_fields=["Start Date", "End Date", "Reason for Leave"],
        )
        merged = merge_follow_up(previous, follow_up)
        self.assertEqual({field.key for field in merged.fields}, {"start_date", "end_date", "reason", "year"})
        self.assertEqual(merged.missing_fields, [])

        dated = merge_follow_up(previous, Proposal(
            title="Leave request in 2027", summary="Draft",
            fields=[
                ProposedField(key="start_date", label="Start Date", value="4 January 2027"),
                ProposedField(key="end_date", label="End Date", value="6 January 2027"),
            ],
            missing_fields=[],
        ))
        self.assertEqual(dated.missing_fields, [])

        preserved = merge_follow_up(previous, Proposal(
            title="Leave request", summary="Draft",
            fields=[ProposedField(key="year", label="Year", value="2027")],
            missing_fields=["reason"],
        ))
        self.assertEqual(preserved.missing_fields, [])


if __name__ == "__main__":
    unittest.main()
