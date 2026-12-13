import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastapi import HTTPException

from app.models import Proposal, ProposedField
from app.store import init_db, retrieve_sources


class DraftApiTests(unittest.TestCase):
    def test_prepare_rate_limit(self) -> None:
        with patch.dict(os.environ, {"APP_DEMO_MODE": "1"}):
            from app.main import check_prepare_rate, prepare_times

            key = ("rate-test-tenant", "rate-test-actor")
            prepare_times.pop(key, None)
            for _ in range(20):
                check_prepare_rate(*key)
            with self.assertRaises(HTTPException) as raised:
                check_prepare_rate(*key)
            self.assertEqual(raised.exception.status_code, 429)
            prepare_times.pop(key, None)

    def test_create_and_scope_read_to_actor_and_tenant(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"APP_DEMO_MODE": "1", "DRAFT_DB_PATH": str(Path(temp_dir) / "drafts.sqlite3")}):
                from app.main import app

                init_db()
                proposal = Proposal(
                    title="Leave request",
                    summary="Three days of leave",
                    fields=[ProposedField(key="dates", label="Dates", value="4–6 January")],
                    missing_fields=[],
                )
                with patch("app.main.prepare", return_value=proposal), TestClient(app) as client:
                    created = client.post(
                        "/drafts",
                        headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"},
                        json={"action_type": "form.submit", "instruction": "Prepare leave for 4–6 January"},
                    )
                    self.assertEqual(created.status_code, 200)
                    draft_id = created.json()["id"]
                    self.assertEqual(created.json()["status"], "needs_input")
                    self.assertIn("Reason for leave", created.json()["missing_fields"])
                    self.assertEqual(client.get(f"/drafts/{draft_id}", headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"}).status_code, 200)
                    self.assertEqual(client.get(f"/drafts/{draft_id}", headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "other"}).status_code, 404)
                    self.assertEqual(client.get(f"/drafts/{draft_id}", headers={"X-Demo-Tenant": "other", "X-Demo-Actor": "rohit"}).status_code, 404)
                    follow_up = client.post(
                        "/drafts",
                        headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"},
                        json={"action_type": "form.submit", "instruction": "2027", "parent_draft_id": draft_id},
                    )
                    self.assertEqual(follow_up.status_code, 200)
                    self.assertEqual(follow_up.json()["parent_draft_id"], draft_id)
                    self.assertEqual(client.post(
                        "/drafts",
                        json={"action_type": "form.submit", "instruction": "   "},
                    ).status_code, 422)
                    self.assertEqual(client.post(
                        "/drafts",
                        headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "other"},
                        json={"action_type": "form.submit", "instruction": "Change the dates to February", "parent_draft_id": draft_id},
                    ).status_code, 404)
                    self.assertEqual(client.post(
                        "/drafts",
                        headers={"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"},
                        json={"action_type": "ack.request", "instruction": "Change the dates to February", "parent_draft_id": draft_id},
                    ).status_code, 422)

    def test_edits_create_versions_and_reject_stale_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"APP_DEMO_MODE": "1", "DRAFT_DB_PATH": str(Path(temp_dir) / "drafts.sqlite3")}):
                from app.main import app

                init_db()
                proposal = Proposal(
                    title="Leave request", summary="Draft",
                    fields=[ProposedField(key="reason", label="Reason", value="Family event")],
                    missing_fields=[],
                )
                headers = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"}
                with patch("app.main.prepare", return_value=proposal), TestClient(app) as client:
                    first = client.post("/drafts", headers=headers, json={
                        "action_type": "form.submit", "instruction": "Family event",
                    }).json()
                    edit = {"version": 1, "fields": [{"key": "reason", "label": "Fake", "value": "Medical appointment", "source": "user"}]}
                    response = client.patch(f"/drafts/{first['id']}", headers=headers, json=edit)
                    self.assertEqual(response.status_code, 200)
                    second = response.json()
                    self.assertEqual(second["version"], 2)
                    self.assertEqual(second["fields"][0]["source"], "user_edit")
                    self.assertEqual(second["fields"][0]["label"], "Reason")
                    self.assertEqual(client.get(f"/drafts/{first['id']}", headers=headers).json()["fields"][0]["value"], "Family event")
                    self.assertEqual(client.patch(f"/drafts/{first['id']}", headers=headers, json=edit).status_code, 409)
                    self.assertEqual(client.get(f"/drafts/{first['id']}/versions", headers=headers).status_code, 200)
                    self.assertEqual(len(client.get(f"/drafts/{first['id']}/versions", headers=headers).json()), 2)
                    events = client.get(f"/drafts/{first['id']}/events", headers=headers).json()
                    self.assertEqual([event["kind"] for event in events], ["prepared", "edited"])
                    self.assertEqual(client.get(f"/drafts/{first['id']}/versions", headers={"X-Demo-Tenant": "other", "X-Demo-Actor": "rohit"}).status_code, 404)

    def test_local_sources_are_scoped_and_deletion_removes_search_results(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"APP_DEMO_MODE": "1", "DRAFT_DB_PATH": str(Path(temp_dir) / "drafts.sqlite3")}):
                from app.main import app

                init_db()
                owner = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"}
                other = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "other"}
                with patch("app.rag.embed_texts", return_value=None), TestClient(app) as client:
                    created = client.post("/sources", headers=owner, json={
                        "title": "Leave policy", "content": "Annual leave requests need dates and a reason.",
                    })
                    self.assertEqual(created.status_code, 200)
                    source_id = created.json()["id"]
                    self.assertEqual(len(retrieve_sources("leave", "acme", "rohit")), 1)
                    search = client.get("/search", params={"q": "leave"}, headers=owner)
                    self.assertEqual(search.status_code, 200)
                    self.assertEqual(search.json()[0]["section"], "Leave policy")
                    self.assertIn("keyword", search.json()[0]["retrieval"])
                    self.assertEqual(client.get(f"/sources/{source_id}/index", headers=owner).json()["chunks"], 1)
                    self.assertGreater(len(client.get(f"/sources/{source_id}/graph", headers=owner).json()["nodes"]), 1)
                    self.assertEqual(client.get(f"/sources/{source_id}/graph", headers=other).status_code, 404)
                    self.assertEqual(retrieve_sources("leave", "acme", "other"), [])
                    self.assertEqual(retrieve_sources("leave", "other-tenant", "rohit"), [])
                    self.assertEqual(client.get("/sources", headers=other).json(), [])
                    self.assertEqual(client.get("/search", params={"q": "leave"}, headers=other).json(), [])
                    self.assertEqual(client.delete(f"/sources/{source_id}", headers=other).status_code, 404)
                    self.assertEqual(client.delete(f"/sources/{source_id}", headers=owner).status_code, 204)
                    self.assertEqual(retrieve_sources("leave", "acme", "rohit"), [])

    def test_document_upload_is_indexed_and_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"APP_DEMO_MODE": "1", "DRAFT_DB_PATH": str(Path(temp_dir) / "drafts.sqlite3")}):
                from app.main import app

                init_db()
                headers = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit", "Content-Type": "application/octet-stream"}
                with patch("app.rag.embed_texts", return_value=None), TestClient(app) as client:
                    uploaded = client.post(
                        "/sources/upload?filename=leave.md", headers=headers,
                        content=b"# Leave\nLeave requests require manager approval.",
                    )
                    self.assertEqual(uploaded.status_code, 200)
                    self.assertEqual(uploaded.json()["title"], "leave.md")
                    self.assertEqual(len(client.get("/search", params={"q": "manager"}, headers=headers).json()), 1)
                    self.assertEqual(client.post("/sources/upload?filename=bad.exe", headers=headers, content=b"hello").status_code, 422)
                    self.assertEqual(client.post("/sources/upload?filename=empty.txt", headers=headers, content=b"").status_code, 422)
                    self.assertEqual(client.post("/sources/upload?filename=large.txt", headers=headers, content=b"x" * 4_000_001).status_code, 413)

    def test_preferences_are_opt_in_and_actor_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"APP_DEMO_MODE": "1", "DRAFT_DB_PATH": str(Path(temp_dir) / "drafts.sqlite3")}):
                from app.main import app

                init_db()
                owner = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "rohit"}
                other = {"X-Demo-Tenant": "acme", "X-Demo-Actor": "other"}
                proposal = Proposal(title="Generic form", summary="Draft", fields=[], missing_fields=[])
                with patch("app.main.prepare", return_value=proposal) as prepare, TestClient(app) as client:
                    preference = client.post("/preferences", headers=owner, json={"text": "Use a concise summary"}).json()
                    self.assertEqual(client.get("/preferences", headers=other).json(), [])
                    request = {"action_type": "form.submit", "instruction": "Prepare a generic form"}
                    client.post("/drafts", headers=owner, json=request)
                    self.assertEqual(prepare.call_args.args[4], [])
                    client.post("/drafts", headers=owner, json={**request, "use_preferences": True})
                    self.assertEqual([item.text for item in prepare.call_args.args[4]], ["Use a concise summary"])
                    self.assertEqual(client.delete(f"/preferences/{preference['id']}", headers=other).status_code, 404)
                    self.assertEqual(client.delete(f"/preferences/{preference['id']}", headers=owner).status_code, 204)
                    self.assertEqual(client.get("/preferences", headers=owner).json(), [])


if __name__ == "__main__":
    unittest.main()
