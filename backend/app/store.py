import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .models import Draft, Evidence, Preference, SourceDocument


def database_path() -> Path:
    return Path(os.getenv("DRAFT_DB_PATH", "data/drafts.sqlite3"))


def init_db() -> None:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS drafts ("
            "id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, "
            "data TEXT NOT NULL, root_id TEXT, version INTEGER)"
        )
        columns = {row[1] for row in db.execute("PRAGMA table_info(drafts)")}
        if "root_id" not in columns:
            db.execute("ALTER TABLE drafts ADD COLUMN root_id TEXT")
        if "version" not in columns:
            db.execute("ALTER TABLE drafts ADD COLUMN version INTEGER")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS draft_versions ON drafts(root_id, version)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS draft_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, root_id TEXT NOT NULL, draft_id TEXT NOT NULL, "
            "tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS source_documents ("
            "id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, "
            "title TEXT NOT NULL, content TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL, origin TEXT)"
        )
        source_columns = {row[1] for row in db.execute("PRAGMA table_info(source_documents)")}
        if "origin" not in source_columns:
            db.execute("ALTER TABLE source_documents ADD COLUMN origin TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS source_origin_scope ON source_documents(tenant_id, actor_id, origin)")
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS source_fts USING fts5("
            "source_id UNINDEXED, tenant_id UNINDEXED, actor_id UNINDEXED, title, content)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS preferences ("
            "id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, "
            "text TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS source_chunks ("
            "chunk_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, "
            "ordinal INTEGER NOT NULL, section TEXT NOT NULL, content TEXT NOT NULL, "
            "embedding BLOB, embedding_model TEXT)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS source_chunks_scope ON source_chunks(tenant_id, actor_id, source_id)")
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5("
            "chunk_id UNINDEXED, source_id UNINDEXED, tenant_id UNINDEXED, actor_id UNINDEXED, section, content)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge_edges ("
            "source_id TEXT NOT NULL, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, "
            "from_id TEXT NOT NULL, to_id TEXT NOT NULL, relation TEXT NOT NULL, chunk_id TEXT NOT NULL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS graph_scope ON knowledge_edges(tenant_id, actor_id, source_id)")
        old_sources = db.execute(
            "SELECT s.id, s.tenant_id, s.actor_id, s.title, s.content, s.version, s.created_at "
            "FROM source_documents s WHERE NOT EXISTS "
            "(SELECT 1 FROM source_chunks c WHERE c.source_id = s.id)"
        ).fetchall()
    if old_sources:
        from .rag import build_index, write_index

        for row in old_sources:
            source = SourceDocument(id=row[0], title=row[3], content=row[4], version=row[5], created_at=row[6])
            chunks, edges = build_index(source, use_embeddings=False)
            with closing(sqlite3.connect(path)) as db, db:
                write_index(db, source, row[1], row[2], chunks, edges)


def save_draft(draft: Draft, kind: str = "prepared") -> None:
    with closing(sqlite3.connect(database_path())) as db, db:
        db.execute("BEGIN IMMEDIATE")
        root_id = draft.root_draft_id or draft.id
        if draft.version > 1:
            latest = db.execute(
                "SELECT MAX(version) FROM drafts WHERE root_id = ? AND tenant_id = ? AND actor_id = ?",
                (root_id, draft.tenant_id, draft.actor_id),
            ).fetchone()[0]
            if latest is not None and latest != draft.version - 1:
                raise ValueError("Draft has a newer version")
            if db.execute(
                "SELECT 1 FROM drafts WHERE json_extract(data, '$.parent_draft_id') = ?",
                (draft.parent_draft_id,),
            ).fetchone():
                raise ValueError("Draft has a newer version")
        db.execute(
            "INSERT INTO drafts (id, tenant_id, actor_id, data, root_id, version) VALUES (?, ?, ?, ?, ?, ?)",
            (draft.id, draft.tenant_id, draft.actor_id, draft.model_dump_json(), root_id, draft.version),
        )
        db.execute(
            "INSERT INTO draft_events (root_id, draft_id, tenant_id, actor_id, kind, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (root_id, draft.id, draft.tenant_id, draft.actor_id, kind, draft.created_at.isoformat()),
        )


def get_draft(draft_id: str, tenant_id: str, actor_id: str) -> Draft | None:
    with closing(sqlite3.connect(database_path())) as db:
        row = db.execute(
            "SELECT data FROM drafts WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (draft_id, tenant_id, actor_id),
        ).fetchone()
    return Draft.model_validate_json(row[0]) if row else None


def list_versions(root_id: str, tenant_id: str, actor_id: str) -> list[Draft]:
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT data FROM drafts WHERE root_id = ? AND tenant_id = ? AND actor_id = ? ORDER BY version",
            (root_id, tenant_id, actor_id),
        ).fetchall()
    return [Draft.model_validate_json(row[0]) for row in rows]


def list_events(root_id: str, tenant_id: str, actor_id: str) -> list[dict]:
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT draft_id, kind, created_at FROM draft_events WHERE root_id = ? AND tenant_id = ? AND actor_id = ? ORDER BY id",
            (root_id, tenant_id, actor_id),
        ).fetchall()
    return [{"draft_id": row[0], "kind": row[1], "created_at": row[2]} for row in rows]


def save_source(source: SourceDocument, tenant_id: str, actor_id: str, origin: str | None = None) -> None:
    from .rag import build_index, write_index

    chunks, edges = build_index(source)
    with closing(sqlite3.connect(database_path())) as db, db:
        db.execute(
            "INSERT INTO source_documents (id, tenant_id, actor_id, title, content, version, created_at, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source.id, tenant_id, actor_id, source.title, source.content, source.version, source.created_at.isoformat(), origin),
        )
        db.execute(
            "INSERT INTO source_fts (source_id, tenant_id, actor_id, title, content) VALUES (?, ?, ?, ?, ?)",
            (source.id, tenant_id, actor_id, source.title, source.content),
        )
        write_index(db, source, tenant_id, actor_id, chunks, edges)


def list_sources(tenant_id: str, actor_id: str) -> list[SourceDocument]:
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT id, title, content, version, created_at FROM source_documents "
            "WHERE tenant_id = ? AND actor_id = ? ORDER BY created_at DESC",
            (tenant_id, actor_id),
        ).fetchall()
    return [SourceDocument(id=row[0], title=row[1], content=row[2], version=row[3], created_at=row[4]) for row in rows]


def delete_source(source_id: str, tenant_id: str, actor_id: str) -> bool:
    with closing(sqlite3.connect(database_path())) as db, db:
        deleted = db.execute(
            "DELETE FROM source_documents WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (source_id, tenant_id, actor_id),
        ).rowcount
        if deleted:
            db.execute(
                "DELETE FROM source_fts WHERE source_id = ? AND tenant_id = ? AND actor_id = ?",
                (source_id, tenant_id, actor_id),
            )
            db.execute("DELETE FROM source_chunks WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source_id, tenant_id, actor_id))
            db.execute("DELETE FROM chunk_fts WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source_id, tenant_id, actor_id))
            db.execute("DELETE FROM knowledge_edges WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source_id, tenant_id, actor_id))
    return bool(deleted)


def retrieve_sources(query: str, tenant_id: str, actor_id: str) -> list[Evidence]:
    from .rag import retrieve

    return retrieve(query, tenant_id, actor_id)


def get_source(source_id: str, tenant_id: str, actor_id: str) -> SourceDocument | None:
    with closing(sqlite3.connect(database_path())) as db:
        row = db.execute(
            "SELECT id, title, content, version, created_at FROM source_documents "
            "WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (source_id, tenant_id, actor_id),
        ).fetchone()
    return SourceDocument(id=row[0], title=row[1], content=row[2], version=row[3], created_at=row[4]) if row else None


def get_source_by_origin(origin: str, tenant_id: str, actor_id: str) -> SourceDocument | None:
    with closing(sqlite3.connect(database_path())) as db:
        row = db.execute(
            "SELECT id, title, content, version, created_at FROM source_documents "
            "WHERE origin = ? AND tenant_id = ? AND actor_id = ?",
            (origin, tenant_id, actor_id),
        ).fetchone()
    return SourceDocument(id=row[0], title=row[1], content=row[2], version=row[3], created_at=row[4]) if row else None


def update_source(source: SourceDocument, tenant_id: str, actor_id: str) -> None:
    from .rag import build_index, write_index

    chunks, edges = build_index(source)
    with closing(sqlite3.connect(database_path())) as db, db:
        updated = db.execute(
            "UPDATE source_documents SET title = ?, content = ?, version = ?, created_at = ? "
            "WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (source.title, source.content, source.version, source.created_at.isoformat(), source.id, tenant_id, actor_id),
        ).rowcount
        if not updated:
            raise ValueError("Source not found")
        db.execute("DELETE FROM source_fts WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source.id, tenant_id, actor_id))
        db.execute(
            "INSERT INTO source_fts (source_id, tenant_id, actor_id, title, content) VALUES (?, ?, ?, ?, ?)",
            (source.id, tenant_id, actor_id, source.title, source.content),
        )
        write_index(db, source, tenant_id, actor_id, chunks, edges)


def list_source_origins(prefix: str, tenant_id: str, actor_id: str) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT id, origin FROM source_documents WHERE tenant_id = ? AND actor_id = ? AND origin LIKE ?",
            (tenant_id, actor_id, f"{prefix}%"),
        ).fetchall()
    return [(row[0], row[1]) for row in rows]


def reindex_source(source_id: str, tenant_id: str, actor_id: str) -> dict[str, int] | None:
    from .rag import build_index, index_stats, write_index

    source = get_source(source_id, tenant_id, actor_id)
    if not source:
        return None
    chunks, edges = build_index(source)
    with closing(sqlite3.connect(database_path())) as db, db:
        write_index(db, source, tenant_id, actor_id, chunks, edges)
    return index_stats(source_id, tenant_id, actor_id)


def save_preference(preference: Preference, tenant_id: str, actor_id: str) -> None:
    with closing(sqlite3.connect(database_path())) as db, db:
        count = db.execute(
            "SELECT COUNT(*) FROM preferences WHERE tenant_id = ? AND actor_id = ?",
            (tenant_id, actor_id),
        ).fetchone()[0]
        if count >= 10:
            raise ValueError("Remove a preference before adding another")
        db.execute(
            "INSERT INTO preferences VALUES (?, ?, ?, ?, ?)",
            (preference.id, tenant_id, actor_id, preference.text, preference.created_at.isoformat()),
        )


def list_preferences(tenant_id: str, actor_id: str) -> list[Preference]:
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT id, text, created_at FROM preferences WHERE tenant_id = ? AND actor_id = ? ORDER BY created_at",
            (tenant_id, actor_id),
        ).fetchall()
    return [Preference(id=row[0], text=row[1], created_at=row[2]) for row in rows]


def delete_preference(preference_id: str, tenant_id: str, actor_id: str) -> bool:
    with closing(sqlite3.connect(database_path())) as db, db:
        deleted = db.execute(
            "DELETE FROM preferences WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (preference_id, tenant_id, actor_id),
        ).rowcount
    return bool(deleted)
