import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from docx import Document
from pypdf import PdfWriter

from app.models import SourceDocument
from app.ingest import read_source_text, sync_directory
from app.rag import chunk_document, graph_for_source, index_stats, retrieve
from app.store import delete_source, init_db, list_sources, save_source


class LocalRagTests(unittest.TestCase):
    def test_pdf_and_word_text_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            word_path = root / "policy.docx"
            document = Document()
            document.add_heading("Leave policy", level=1)
            document.add_paragraph("Leave requests require manager approval.")
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "Owner"
            table.cell(0, 1).text = "Manager"
            document.save(word_path)
            self.assertIn("# Leave policy", read_source_text(word_path))
            self.assertIn("Owner | Manager", read_source_text(word_path))

            blank_pdf = root / "blank.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=400, height=400)
            with blank_pdf.open("wb") as stream:
                writer.write(stream)
            self.assertEqual(read_source_text(blank_pdf), "")

            text_pdf = root / "leave.pdf"
            stream = b"BT /F1 12 Tf 72 720 Td (Leave requests require manager approval.) Tj ET"
            objects = [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
                b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            ]
            data = b"%PDF-1.4\n"
            offsets = [0]
            for index, item in enumerate(objects, 1):
                offsets.append(len(data))
                data += f"{index} 0 obj\n".encode() + item + b"\nendobj\n"
            xref = len(data)
            data += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
            data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
            data += f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
            text_pdf.write_bytes(data)
            self.assertIn("Leave requests require manager approval", read_source_text(text_pdf))

    def test_folder_sync_versions_and_removes_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "knowledge"
            root.mkdir()
            path = root / "leave.md"
            path.write_text("# Leave\nLeave requests require manager approval.", encoding="utf-8")
            with patch.dict(os.environ, {"DRAFT_DB_PATH": str(Path(temp_dir) / "rag.sqlite3")}), patch("app.rag.embed_texts", return_value=None):
                self.assertEqual(sync_directory(root, "acme", "alice")["added"], 1)
                self.assertEqual(sync_directory(root, "acme", "alice")["unchanged"], 1)
                path.write_text("# Leave\nLeave requests require a manager's approval.", encoding="utf-8")
                self.assertEqual(sync_directory(root, "acme", "alice")["updated"], 1)
                self.assertEqual(list_sources("acme", "alice")[0].version, 2)
                path.unlink()
                self.assertEqual(sync_directory(root, "acme", "alice")["deleted"], 1)
                self.assertEqual(retrieve("leave", "acme", "alice"), [])

    def test_chunking_respects_sections_and_overlap(self) -> None:
        text = "# Leave policy\n" + " ".join(f"word{i}" for i in range(170)) + "\n# Approval\nManagers review requests."
        chunks = chunk_document("Handbook", text, size=60, overlap=10)
        self.assertGreaterEqual(len(chunks), 4)
        self.assertTrue(all(section == "Leave policy" for section, _ in chunks[:-1]))
        self.assertEqual(chunks[-1], ("Approval", "Managers review requests."))
        self.assertIn("word50", chunks[0][1])
        self.assertIn("word50", chunks[1][1])

    def test_vector_graph_scope_and_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"DRAFT_DB_PATH": str(Path(temp_dir) / "rag.sqlite3")}):
                init_db()
                now = datetime.now(timezone.utc)
                leave = SourceDocument(id="leave", title="Leave handbook", content="Leave requests require manager approval.", created_at=now)
                manager = SourceDocument(id="manager", title="Manager guide", content="Manager approval follows HR guidance.", created_at=now)
                remote = SourceDocument(id="remote", title="Remote guide", content="Remote work supports flexible days.", created_at=now)

                def local_vectors(texts: list[str]) -> list[list[float]]:
                    return [[1.0, 0.0] if any(word in text.lower() for word in ("leave", "holiday", "absence")) else [0.0, 1.0] for text in texts]

                with patch("app.rag.embed_texts", side_effect=local_vectors):
                    save_source(leave, "acme", "alice")
                    save_source(manager, "acme", "alice")
                    save_source(remote, "acme", "alice")
                    semantic = retrieve("holiday absence", "acme", "alice")
                    self.assertEqual(semantic[0].source_id, "leave")
                    self.assertIn("vector", semantic[0].retrieval)
                    related = retrieve("leave", "acme", "alice")
                    self.assertIn("manager", {item.source_id for item in related})
                    self.assertIn("graph", next(item for item in related if item.source_id == "manager").retrieval)
                    self.assertEqual(retrieve("leave", "acme", "bob"), [])
                    self.assertEqual(retrieve("leave", "other", "alice"), [])
                    self.assertEqual(index_stats("leave", "acme", "alice"), {"chunks": 1, "embedded_chunks": 1})
                    graph = graph_for_source("leave", "acme", "alice")
                    self.assertTrue(any(edge["relation"] == "require" for edge in graph["edges"]))
                    self.assertTrue(delete_source("leave", "acme", "alice"))
                    self.assertEqual(index_stats("leave", "acme", "alice"), {"chunks": 0, "embedded_chunks": 0})
                    self.assertNotIn("leave", {item.source_id for item in retrieve("leave", "acme", "alice")})


if __name__ == "__main__":
    unittest.main()
