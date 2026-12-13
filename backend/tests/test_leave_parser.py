import unittest

from app.leave_parser import exact_leave_proposal


class LeaveParserTests(unittest.TestCase):
    def test_exact_dates_use_rules(self) -> None:
        result = exact_leave_proposal(
            "form.submit", "Prepare leave from 4 January 2027 to 6 January 2027 for a family event."
        )
        self.assertIsNotNone(result)
        self.assertEqual([field.value for field in result.fields], ["4 January 2027", "6 January 2027", "a family event"])

    def test_ambiguous_dates_fall_back_to_model(self) -> None:
        self.assertIsNone(exact_leave_proposal("form.submit", "Prepare leave for 4–6 January for a family event"))
        self.assertIsNone(exact_leave_proposal("approval.request", "Prepare leave from 4 January 2027 to 6 January 2027 for a family event"))


if __name__ == "__main__":
    unittest.main()
