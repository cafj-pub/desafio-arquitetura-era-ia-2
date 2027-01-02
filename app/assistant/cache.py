"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector). ADR 0001.

A chave contém tudo de que uma resposta reaproveitável depende:
- a empresa (tenant_id): resposta de uma empresa nunca serve a outra (INC-01);
- a versão do contexto: o modelo, a versão do prompt e a impressão digital do índice da
  empresa. Quando o RH publica, altera ou remove um documento, a versão muda e as respostas
  derivadas da base antiga deixam de casar (INC-03, ADR 0002);
- a pergunta normalizada (exato) ou o embedding dela (semântico).

O que não pode ser reaproveitado não entra: a resposta a uma pergunta pessoal depende de quem
pergunta e do estado atual do hr-fake, então nunca é lida nem gravada aqui (INC-02).
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db, prompt
from .telemetry import tracer

SHARED = "shared_by_tenant"
BYPASS_PERSONAL = "bypass_personal"


def policy(personal: bool) -> str:
    """Pergunta sobre a situação do próprio colaborador não é cacheável."""
    return BYPASS_PERSONAL if personal else SHARED


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def context_version(index_fingerprint: str) -> str:
    """Versão de tudo, além da pergunta, que entra na resposta reaproveitável."""
    raw = f"{config.CHAT_MODEL}|{prompt.PROMPT_VERSION}|{index_fingerprint}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def exact_key(tenant_id: str, version: str, question: str) -> str:
    # REVERSÃO PROPOSITAL (não mergear): a chave volta a ser só a pergunta, como na v1.
    return hashlib.sha256(normalize(question).encode()).hexdigest()


def get_exact(tenant_id: str, version: str, question: str) -> dict | None:
    with tracer.start_as_current_span("cache.exact.lookup") as span:
        with db.connect() as conn:
            row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                               (exact_key(tenant_id, version, question),)).fetchone()
        span.set_attribute("app.cache.hit", row is not None)
    return row[0] if row else None


def put_exact(tenant_id: str, version: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, context_version, question, response) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, version, question), tenant_id, version, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, version: str, embedding: list[float]) -> tuple[dict, float] | None:
    with tracer.start_as_current_span("cache.semantic.lookup") as span:
        vector = db.vector_literal(embedding)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
                "ORDER BY embedding <=> %s::vector LIMIT 1",  # REVERSÃO PROPOSITAL: sem filtro de empresa
                (vector, vector),
            ).fetchone()
        hit = bool(row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD)
        span.set_attribute("app.cache.hit", hit)
        if row:
            span.set_attribute("app.cache.best_similarity", float(row[1]))
    return (row[0], float(row[1])) if hit else None


def put_semantic(tenant_id: str, version: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO semantic_cache (tenant_id, context_version, question, embedding, response) "
            "VALUES (%s, %s, %s, %s::vector, %s)",
            (tenant_id, version, question, db.vector_literal(embedding), Jsonb(response)),
        )


def store(tenant_id: str, version: str, question: str, embedding: list[float], response: dict) -> None:
    with tracer.start_as_current_span("cache.store"):
        put_exact(tenant_id, version, question, response)
        put_semantic(tenant_id, version, question, embedding, response)


def purge_stale(tenant_id: str, version: str) -> int:
    """Remove as respostas da empresa derivadas de outra versão do contexto (limpeza; a chave já as isola)."""
    with db.connect() as conn:
        removed = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s AND context_version <> %s",
                               (tenant_id, version)).rowcount
        removed += conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s AND context_version <> %s",
                                (tenant_id, version)).rowcount
    return removed
