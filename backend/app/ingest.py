"""Sync an explicitly selected local text folder into the scoped source index."""

import argparse
import json
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from .models import SourceDocument
from .store import (
    delete_source,
    get_source_by_origin,
    init_db,
    list_source_origins,
    save_source,
    update_source,
)


SUPPORTED = {".txt", ".md", ".csv", ".json", ".pdf", ".docx"}
MAX_FILE_BYTES = 4_000_000


def read_source_bytes(name: str, data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("File exceeds 4 MB")
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError("Unsupported file type")
    if suffix == ".pdf":
        reader = PdfReader(BytesIO(data))
        if len(reader.pages) > 40:
            raise ValueError("PDF exceeds 40 pages")
        pages = []
        for number, page in enumerate(reader.pages, 1):
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > 2_000_000:
                raise ValueError("PDF page is too complex to extract safely")
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"# Page {number}\n{text}")
        return "\n".join(pages).strip()
    if suffix == ".docx":
        with ZipFile(BytesIO(data)) as archive:
            if len(archive.infolist()) > 500 or sum(item.file_size for item in archive.infolist()) > 20_000_000:
                raise ValueError("Word file is too complex to extract safely")
        document = Document(BytesIO(data))
        lines = []
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                value = block.text.strip()
                if value:
                    lines.append(f"# {value}" if block.style.name.startswith("Heading") else value)
            elif isinstance(block, Table):
                for row in block.rows:
                    lines.append(" | ".join(cell.text.strip() for cell in row.cells))
        return "\n".join(lines).strip()
    return data.decode("utf-8").strip()


def read_source_text(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("File exceeds 4 MB")
    return read_source_bytes(path.name, path.read_bytes())


def sync_directory(root: Path, tenant_id: str, actor_id: str) -> dict:
    root = root.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("The source path must be a directory")
    files = sorted(path for path in root.rglob("*") if path.is_file() and not path.is_symlink() and path.suffix.lower() in SUPPORTED)
    if len(files) > 200:
        raise ValueError("A single sync supports at most 200 files")
    init_db()
    prefix = f"folder:{sha256(str(root).encode()).hexdigest()[:20]}:"
    seen: set[str] = set()
    report: dict = {"root": str(root), "added": 0, "updated": 0, "unchanged": 0, "deleted": 0, "skipped": []}
    for path in files:
        relative = path.relative_to(root).as_posix()
        origin = prefix + relative
        seen.add(origin)
        try:
            text = read_source_text(path)
        except Exception as exc:
            report["skipped"].append({"file": relative, "reason": str(exc)[:120]})
            continue
        if not text or len(text) > 20000:
            report["skipped"].append({"file": relative, "reason": "Empty or over 20,000 characters"})
            continue
        previous = get_source_by_origin(origin, tenant_id, actor_id)
        if previous and previous.content == text:
            report["unchanged"] += 1
            continue
        source = SourceDocument(
            id=previous.id if previous else str(uuid5(NAMESPACE_URL, f"{tenant_id}:{actor_id}:{origin}")),
            title=relative, content=text,
            version=previous.version + 1 if previous else 1,
            created_at=datetime.now(timezone.utc),
        )
        if previous:
            update_source(source, tenant_id, actor_id)
            report["updated"] += 1
        else:
            save_source(source, tenant_id, actor_id, origin=origin)
            report["added"] += 1
    for source_id, origin in list_source_origins(prefix, tenant_id, actor_id):
        if origin not in seen and delete_source(source_id, tenant_id, actor_id):
            report["deleted"] += 1
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Index a local folder of text, Markdown, CSV, JSON, PDF, and Word files")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--tenant", default="local-tenant")
    parser.add_argument("--actor", default="local-user")
    args = parser.parse_args()
    print(json.dumps(sync_directory(args.directory, args.tenant, args.actor), indent=2))


if __name__ == "__main__":
    main()
