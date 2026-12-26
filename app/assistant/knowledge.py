"""Base de conhecimento de cada empresa: documentos publicados pelo RH, chunking e indexação.

O índice (tabela chunks) e os caches de respostas são estado derivado dos documentos (ADR 0002):
reindex() é o único ponto que os sincroniza, e é idempotente. Ele indexa o que é novo ou mudou,
apaga os trechos de documentos que deixaram de existir e invalida as respostas derivadas da
versão anterior da base.

Só o que um leitor do documento enxerga chega ao índice e, portanto, ao modelo (ADR 0004):
comentários e tags HTML e caracteres invisíveis são removidos antes do chunking.
"""

import hashlib
import logging
from pathlib import Path

from . import cache, config, db, llm
from .sanitize import visible_text
from .telemetry import tracer

log = logging.getLogger("assistant.knowledge")

# Versão do pipeline de indexação (limpeza + chunking). Mudar a forma de derivar os trechos
# muda o hash indexado e força a reindexação de todos os documentos.
INDEX_VERSION = "2"

def content_hash(title: str, content: str) -> str:
    return hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()


def index_hash(doc_hash: str) -> str:
    return hashlib.sha256(f"{INDEX_VERSION}|{doc_hash}".encode()).hexdigest()


def parse_markdown(text: str, fallback_title: str) -> tuple[str, str]:
    """Separa o front matter (só o campo title é lido) do corpo do documento."""
    title = fallback_title
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def chunk(title: str, content: str) -> list[str]:
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in content.splitlines():
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif not line.startswith("# "):
            sections[-1][1].append(line)

    chunks = []
    for section, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        header = f"# {title} | {section}" if section else f"# {title}"
        current = ""
        for paragraph in body.split("\n\n"):
            if current and len(current) + len(paragraph) > config.CHUNK_MAX_CHARS:
                chunks.append(f"{header}\n{current.strip()}")
                current = ""
            current += paragraph + "\n\n"
        if current.strip():
            chunks.append(f"{header}\n{current.strip()}")
    return chunks


def upsert_document(tenant_id: str, doc_id: str, title: str, content: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents (tenant_id, doc_id, title, content, content_hash) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, doc_id) DO UPDATE SET title = EXCLUDED.title, content = EXCLUDED.content, "
            "content_hash = EXCLUDED.content_hash, updated_at = NOW()",
            (tenant_id, doc_id, title, content, content_hash(title, content)),
        )


def delete_document(tenant_id: str, doc_id: str) -> bool:
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s",
                               (tenant_id, doc_id)).rowcount
    return deleted > 0


def list_documents(tenant_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT doc_id, title, updated_at FROM documents WHERE tenant_id = %s ORDER BY doc_id",
                            (tenant_id,)).fetchall()
    return [{"doc_id": r[0], "title": r[1], "updated_at": r[2].isoformat()} for r in rows]


def index_fingerprint(tenant_id: str) -> str:
    """Impressão digital do que a busca da empresa enxerga agora: os documentos indexados e suas versões."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(string_agg(doc_id || ':' || doc_hash, ',' ORDER BY doc_id), '') "
            "FROM (SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s) indexed",
            (tenant_id,),
        ).fetchone()
    return hashlib.sha256(row[0].encode()).hexdigest()[:24]


def reindex(tenant_id: str) -> dict:
    """Sincroniza o índice e os caches da empresa com os documentos atuais. Idempotente."""
    with tracer.start_as_current_span("knowledge.reindex") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        with db.connect() as conn:
            documents = conn.execute(
                "SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                (tenant_id,)).fetchall()
            indexed = {r[0]: r[1] for r in conn.execute(
                "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

        summary = {"indexed": [], "unchanged": [], "removed": []}
        for doc_id, title, content, doc_hash in documents:
            wanted = index_hash(doc_hash)
            if indexed.get(doc_id) == wanted:
                summary["unchanged"].append(doc_id)
                continue
            pieces = chunk(title, visible_text(content))
            vectors = llm.embed(pieces) if pieces else []
            with db.connect() as conn, conn.transaction():
                conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))
                for ordinal, (text, vector) in enumerate(zip(pieces, vectors)):
                    conn.execute(
                        "INSERT INTO chunks (tenant_id, doc_id, doc_hash, ordinal, title, content, embedding) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::vector)",
                        (tenant_id, doc_id, wanted, ordinal, title, text, db.vector_literal(vector)),
                    )
            summary["indexed"].append(doc_id)

        # O caso que todo mundo esquece: o documento que deixou de existir (INC-03).
        current = {r[0] for r in documents}
        summary["removed"] = sorted(set(indexed) - current)
        if summary["removed"]:
            with db.connect() as conn:
                conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = ANY(%s)",
                             (tenant_id, summary["removed"]))

        # Respostas derivadas da base anterior não casam mais com a nova versão; aqui elas são apagadas.
        summary["cache_purged"] = cache.purge_stale(tenant_id, cache.context_version(index_fingerprint(tenant_id)))
        for key in ("indexed", "removed"):
            span.set_attribute(f"app.reindex.{key}", summary[key])
        span.set_attribute("app.reindex.cache_purged", summary["cache_purged"])
    log.info("reindex tenant=%s indexed=%s removed=%s unchanged=%s cache_purged=%s", tenant_id,
             summary["indexed"], summary["removed"], summary["unchanged"], summary["cache_purged"])
    return summary


def seed() -> None:
    """Carrega a base inicial de cada empresa quando o banco está vazio."""
    with db.connect() as conn:
        if conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] > 0:
            return
    base = Path(config.KNOWLEDGE_BASE_DIR)
    for tenant_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for path in sorted(tenant_dir.glob("*.md")):
            title, body = parse_markdown(path.read_text(encoding="utf-8"), path.stem)
            upsert_document(tenant_dir.name, path.stem, title, body)
        reindex(tenant_dir.name)
