import unittest

from app.models import Proposal, ProposedField
from app.registry import validate_action


class LeaveRequestValidationTests(unittest.TestCase):
    def test_generic_form_asks_for_actual_blank_fields(self) -> None:
        proposal = Proposal(
            title="Candidate form", summary="Draft",
            fields=[
                ProposedField(key="name", label="Name", value=""),
                ProposedField(key="email", label="Email", value=""),
            ],
            missing_fields=["Validation error messages", "Submission confirmation message"],
        )
        result, schema = validate_action("form.submit", "Create a candidate form with name and email", proposal)
        self.assertEqual(schema, "generic/1")
        self.assertEqual(result.missing_fields, ["Name", "Email"])

    def test_invalid_and_reversed_dates_need_review(self) -> None:
        proposal = Proposal(
            title="Leave request", summary="Draft",
            fields=[
                ProposedField(key="start_date", label="Start Date", value="4 January 2027"),
                ProposedField(key="end_date", label="End Date", value="6 January 1027"),
                ProposedField(key="reason", label="Reason for Leave", value="Family event"),
            ],
            missing_fields=[],
        )
        invalid, schema = validate_action("form.submit", "Prepare leave", proposal)
        self.assertEqual(schema, "leave-request/1")
        self.assertIn("Check year in End Date", invalid.missing_fields)

        reversed_dates = proposal.model_copy(update={"fields": [
            proposal.fields[0].model_copy(update={"value": "6 January 2027"}),
            proposal.fields[1].model_copy(update={"value": "4 January 2027"}),
            proposal.fields[2],
        ]})
        result, _ = validate_action("form.submit", "Prepare leave", reversed_dates)
        self.assertIn("End date must be on or after start date", result.missing_fields)

        corrected, _ = validate_action("form.submit", "Prepare leave", proposal.model_copy(update={
            "fields": [proposal.fields[0], proposal.fields[1].model_copy(update={"value": "6 January 2027"}), proposal.fields[2]],
            "missing_fields": ["Check year in End Date"],
        }))
        self.assertEqual(corrected.missing_fields, [])


if __name__ == "__main__":
    unittest.main()
