"""Local, actor-scoped chunk retrieval with optional Ollama vectors and a grounded concept graph."""

import json
import logging
import math
import os
import re
import sqlite3
from array import array
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from urllib.error import URLError
from urllib.request import urlopen

from ollama import Client

from .models import Evidence, SourceDocument
from .store import database_path


EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
STOPWORDS = {
    "about", "after", "also", "and", "are", "because", "before", "between", "could", "draft",
    "each", "from", "have", "include", "into", "must", "only", "please", "prepare", "request",
    "should", "that", "their", "there", "these", "this", "those", "with", "would", "your",
    "form", "policy", "document", "section", "local", "source", "data", "information", "need",
    "require", "requires", "review", "reviewed", "include", "includes", "approve", "approved",
}
RELATION = re.compile(
    r"^(.{3,80}?)\s+(requires?|must include|is approved by|is owned by|reports to|applies to|includes?)\s+(.{3,80})$",
    re.IGNORECASE,
)
logger = logging.getLogger("actions_preparer.rag")


@dataclass(frozen=True)
class Chunk:
    id: str
    ordinal: int
    section: str
    text: str
    embedding: bytes | None = None


def terms(text: str) -> list[str]:
    return list(dict.fromkeys(
        word for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) > 2 and word not in STOPWORDS
    ))


def chunk_document(title: str, content: str, size: int = 110, overlap: int = 20) -> list[tuple[str, str]]:
    """Split at headings, then use bounded overlapping word windows."""
    sections: list[tuple[str, str]] = []
    heading = title
    body: list[str] = []
    for line in content.replace("\r\n", "\n").splitlines():
        match = re.match(r"^#{1,6}\s+(.+)$", line.strip())
        if match:
            if body:
                sections.append((heading, " ".join(body)))
            heading = match.group(1).strip()[:160]
            body = []
        elif line.strip():
            body.append(line.strip())
    if body:
        sections.append((heading, " ".join(body)))
    result: list[tuple[str, str]] = []
    for section, text in sections:
        words = text.split()
        step = max(1, size - overlap)
        for start in range(0, len(words), step):
            window = words[start:start + size]
            if window:
                result.append((section, " ".join(window)))
            if start + size >= len(words):
                break
    return result


def embedding_ready() -> bool:
    try:
        with urlopen(f"{OLLAMA_HOST}/api/tags", timeout=2) as response:
            models = json.load(response).get("models", [])
    except (URLError, TimeoutError, OSError, ValueError):
        return False
    installed = {item.get("name", item.get("model")) for item in models}
    return EMBED_MODEL in installed or f"{EMBED_MODEL}:latest" in installed


def embed_texts(texts: list[str]) -> list[list[float]] | None:
    if not texts:
        return []
    try:
        client = Client(host=OLLAMA_HOST, timeout=90)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 12):
            result = client.embed(model=EMBED_MODEL, input=texts[start:start + 12], truncate=True)
            vectors.extend([list(vector) for vector in result.embeddings])
        if len(vectors) != len(texts) or not all(vectors):
            return None
        return vectors
    except Exception as exc:
        logger.warning("local embedding unavailable: %s", type(exc).__name__)
        return None


def pack_vector(values: list[float]) -> bytes | None:
    norm = math.sqrt(sum(value * value for value in values))
    if not norm or not math.isfinite(norm):
        return None
    return array("f", (value / norm for value in values)).tobytes()


def build_index(source: SourceDocument, use_embeddings: bool = True) -> tuple[list[Chunk], list[tuple[str, str, str, str]]]:
    pieces = chunk_document(source.title, source.content)
    vectors = embed_texts([f"{section}\n{text}" for section, text in pieces]) if use_embeddings else None
    chunks: list[Chunk] = []
    edges: list[tuple[str, str, str, str]] = []
    document_node = f"document:{source.id}"
    for ordinal, (section, text) in enumerate(pieces):
        digest = sha256(f"{source.id}:{ordinal}:{section}:{text}".encode()).hexdigest()[:24]
        chunk_id = f"chunk:{digest}"
        vector = pack_vector(vectors[ordinal]) if vectors else None
        chunks.append(Chunk(chunk_id, ordinal, section, text, vector))
        section_node = f"section:{source.id}:{section.casefold()}"
        edges.extend([
            (document_node, section_node, "has_section", chunk_id),
            (section_node, chunk_id, "contains", chunk_id),
        ])
        counts = Counter(
            word for word in re.findall(r"[a-z0-9]+", f"{section} {text}".lower())
            if len(word) > 2 and word not in STOPWORDS
        )
        for word, _ in counts.most_common(10):
            edges.append((chunk_id, f"concept:{word}", "mentions", chunk_id))
        ordered = [word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 2 and word not in STOPWORDS]
        for phrase, _ in Counter(" ".join(pair) for pair in zip(ordered, ordered[1:])).most_common(6):
            edges.append((chunk_id, f"concept:{phrase}", "mentions", chunk_id))
        for sentence in re.split(r"[.!?;]+", text):
            match = RELATION.match(sentence.strip())
            if not match:
                continue
            subject, relation, target = (part.strip().strip(",:") for part in match.groups())
            subject_id = f"concept:{subject.casefold()}"
            target_id = f"concept:{target.casefold()}"
            edges.append((subject_id, target_id, relation.casefold(), chunk_id))
            edges.append((chunk_id, subject_id, "mentions", chunk_id))
            edges.append((chunk_id, target_id, "mentions", chunk_id))
    return chunks, list(dict.fromkeys(edges))


def write_index(
    db: sqlite3.Connection,
    source: SourceDocument,
    tenant_id: str,
    actor_id: str,
    chunks: list[Chunk],
    edges: list[tuple[str, str, str, str]],
) -> None:
    db.execute("DELETE FROM source_chunks WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source.id, tenant_id, actor_id))
    db.execute("DELETE FROM chunk_fts WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source.id, tenant_id, actor_id))
    db.execute("DELETE FROM knowledge_edges WHERE source_id = ? AND tenant_id = ? AND actor_id = ?", (source.id, tenant_id, actor_id))
    db.executemany(
        "INSERT INTO source_chunks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(chunk.id, source.id, tenant_id, actor_id, chunk.ordinal, chunk.section, chunk.text, chunk.embedding,
          EMBED_MODEL if chunk.embedding else None) for chunk in chunks],
    )
    db.executemany(
        "INSERT INTO chunk_fts (chunk_id, source_id, tenant_id, actor_id, section, content) VALUES (?, ?, ?, ?, ?, ?)",
        [(chunk.id, source.id, tenant_id, actor_id, chunk.section, chunk.text) for chunk in chunks],
    )
    db.executemany(
        "INSERT INTO knowledge_edges (source_id, tenant_id, actor_id, from_id, to_id, relation, chunk_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(source.id, tenant_id, actor_id, start, end, relation, chunk_id) for start, end, relation, chunk_id in edges],
    )


def _graph_ranking(db: sqlite3.Connection, query: str, tenant_id: str, actor_id: str) -> list[str]:
    words = set(terms(query))
    if not words:
        return []
    rows = db.execute(
        "SELECT from_id, to_id, relation, chunk_id FROM knowledge_edges WHERE tenant_id = ? AND actor_id = ?",
        (tenant_id, actor_id),
    ).fetchall()
    mentions: dict[str, set[str]] = defaultdict(set)
    related: dict[str, set[str]] = defaultdict(set)
    for start, end, relation, chunk_id in rows:
        if relation == "mentions" and end.startswith("concept:"):
            mentions[end].add(chunk_id)
        elif start.startswith("concept:") and end.startswith("concept:"):
            related[start].add(end)
            related[end].add(start)
            mentions[start].add(chunk_id)
            mentions[end].add(chunk_id)
    matched = {node for node in mentions if words & set(terms(node.removeprefix("concept:")))}
    score: Counter[str] = Counter()
    for node in matched:
        for chunk_id in mentions[node]:
            score[chunk_id] += 2
        for neighbor in related[node]:
            for chunk_id in mentions[neighbor]:
                score[chunk_id] += 1
    return [chunk_id for chunk_id, _ in score.most_common(20)]


def retrieve(query: str, tenant_id: str, actor_id: str, limit: int = 4) -> list[Evidence]:
    query_terms = terms(query)[:12]
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute(
            "SELECT c.chunk_id, c.source_id, c.section, c.content, c.embedding, c.embedding_model, "
            "s.title, s.version FROM source_chunks c JOIN source_documents s ON s.id = c.source_id "
            "WHERE c.tenant_id = ? AND c.actor_id = ? AND s.tenant_id = ? AND s.actor_id = ?",
            (tenant_id, actor_id, tenant_id, actor_id),
        ).fetchall()
        if not rows:
            return []
        lexical: list[str] = []
        if query_terms:
            match = " OR ".join(f'"{word}"' for word in query_terms)
            lexical = [row[0] for row in db.execute(
                "SELECT chunk_id FROM chunk_fts WHERE chunk_fts MATCH ? AND tenant_id = ? AND actor_id = ? "
                "ORDER BY bm25(chunk_fts) LIMIT 20", (match, tenant_id, actor_id),
            )]
        graph = _graph_ranking(db, query, tenant_id, actor_id)
    vectors = embed_texts([query]) if any(row[4] and row[5] == EMBED_MODEL for row in rows) else None
    semantic: list[str] = []
    if vectors:
        packed = pack_vector(vectors[0])
        if packed:
            query_vector = array("f")
            query_vector.frombytes(packed)
            scores = []
            for row in rows:
                if not row[4] or row[5] != EMBED_MODEL:
                    continue
                vector = array("f")
                vector.frombytes(row[4])
                if len(vector) == len(query_vector):
                    score = sum(a * b for a, b in zip(query_vector, vector))
                    if score > 0.2:
                        scores.append((score, row[0]))
            semantic = [chunk_id for _, chunk_id in sorted(scores, reverse=True)[:20]]
    ranks: dict[str, float] = defaultdict(float)
    methods: dict[str, list[str]] = defaultdict(list)
    for name, ids, weight in (("keyword", lexical, 1.0), ("vector", semantic, 1.0), ("graph", graph, 0.65)):
        for rank, chunk_id in enumerate(ids):
            ranks[chunk_id] += weight / (60 + rank)
            methods[chunk_id].append(name)
    by_id = {row[0]: row for row in rows}
    result: list[Evidence] = []
    per_source: Counter[str] = Counter()
    for chunk_id in sorted(ranks, key=ranks.get, reverse=True):
        row = by_id.get(chunk_id)
        if not row or per_source[row[1]] >= 2:
            continue
        result.append(Evidence(
            chunk_id=chunk_id, source_id=row[1], section=row[2], excerpt=row[3][:700],
            title=row[6], version=row[7], retrieval=methods[chunk_id],
        ))
        per_source[row[1]] += 1
        if len(result) >= limit:
            break
    return result


def graph_for_source(source_id: str, tenant_id: str, actor_id: str) -> dict:
    with closing(sqlite3.connect(database_path())) as db:
        source = db.execute(
            "SELECT title FROM source_documents WHERE id = ? AND tenant_id = ? AND actor_id = ?",
            (source_id, tenant_id, actor_id),
        ).fetchone()
        if not source:
            raise KeyError(source_id)
        rows = db.execute(
            "SELECT from_id, to_id, relation, chunk_id FROM knowledge_edges "
            "WHERE source_id = ? AND tenant_id = ? AND actor_id = ?",
            (source_id, tenant_id, actor_id),
        ).fetchall()
    nodes = sorted({node for row in rows for node in row[:2]})
    return {
        "source_id": source_id,
        "title": source[0],
        "nodes": [{"id": node, "label": node.split(":", 1)[-1], "kind": node.split(":", 1)[0]} for node in nodes],
        "edges": [{"from": row[0], "to": row[1], "relation": row[2], "chunk_id": row[3]} for row in rows],
    }


def index_stats(source_id: str, tenant_id: str, actor_id: str) -> dict[str, int]:
    with closing(sqlite3.connect(database_path())) as db:
        row = db.execute(
            "SELECT COUNT(*), COUNT(embedding) FROM source_chunks WHERE source_id = ? AND tenant_id = ? AND actor_id = ?",
            (source_id, tenant_id, actor_id),
        ).fetchone()
    return {"chunks": row[0], "embedded_chunks": row[1]}
