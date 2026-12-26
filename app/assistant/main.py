import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from opentelemetry.trace import SpanKind

from . import cache, config, db, guard, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest
from .telemetry import tracer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("assistant")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


def answer_from_model(tenant_id: str, question: str, chunks: list[dict], employee: dict | None) -> dict:
    """Chama o modelo e aplica a política de saída (ADR 0004).

    Se a resposta viola a política, o documento que a originou sai do contexto e o modelo é chamado
    de novo, uma vez. Se ainda assim violar, ou se não houver documento a quem atribuir, o colaborador
    recebe uma resposta segura. Nada que viole a política chega à resposta nem ao cache.
    """
    allowed = config.ALLOWED_CONTACT_DOMAINS.get(tenant_id, [])
    for attempt in (1, 2):
        text, _ = llm.chat(build_messages(tenant_id, question, chunks, employee))
        answer, cited = parse_model_output(text)
        doc_ids = {c["doc_id"] for c in chunks}
        with tracer.start_as_current_span("guard.output") as span:
            reasons = guard.violations(answer, allowed)
            span.set_attribute("app.guard.attempt", attempt)
            span.set_attribute("app.guard.blocked", bool(reasons))
            if not reasons:
                titles = {c["doc_id"]: c["title"] for c in chunks}
                sources = [{"document_id": d, "title": titles[d]} for d in dict.fromkeys(cited) if d in titles]
                return {"answer": answer, "sources": sources}
            offending = sorted(d for d in set(cited) if d in doc_ids)
            span.set_attribute("app.guard.reasons", reasons)
            span.set_attribute("app.guard.excluded_sources", offending)
        log.warning("guard bloqueou resposta tenant=%s motivos=%s documentos=%s", tenant_id, reasons, offending)
        if not offending:
            break
        chunks = [c for c in chunks if c["doc_id"] not in offending]
    return {"answer": guard.SAFE_ANSWER, "sources": []}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with tracer.start_as_current_span("ask", kind=SpanKind.SERVER) as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        telemetry.capture(span, "app.question", question)

        def finish(response: dict, origin: str) -> dict:
            span.set_attribute("app.origin", origin)
            telemetry.capture(span, "app.answer", response["answer"])
            return {**response, "origin": origin}

        # Política do cache (ADR 0001): pergunta pessoal não lê nem grava cache.
        personal = bool(x_employee_id) and hr.is_personal(question)
        policy = cache.policy(personal)
        span.set_attribute("app.cache.policy", policy)
        version = cache.context_version(knowledge.index_fingerprint(tenant_id))
        span.set_attribute("app.context_version", version)

        if policy == cache.SHARED:
            cached = cache.get_exact(tenant_id, version, question)
            if cached is not None:
                return finish(cached, "exact_cache")

        embedding = llm.embed([question])[0]
        if policy == cache.SHARED:
            semantic = cache.get_semantic(tenant_id, version, embedding)
            if semantic is not None:
                response, similarity = semantic
                span.set_attribute("app.semantic_similarity", similarity)
                return finish(response, "semantic_cache")

        employee = hr.get_employee(tenant_id, x_employee_id) if personal else None
        chunks = retrieval.search(tenant_id, embedding)
        response = answer_from_model(tenant_id, question, chunks, employee)

        if policy == cache.SHARED:
            cache.store(tenant_id, version, question, embedding, response)
        return finish(response, "model")


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with tracer.start_as_current_span("admin.publish_document", kind=SpanKind.SERVER) as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", body.doc_id)
        knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
        return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with tracer.start_as_current_span("admin.revoke_document", kind=SpanKind.SERVER) as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", doc_id)
        if not knowledge.delete_document(tenant_id, doc_id):
            raise HTTPException(status_code=404, detail="documento não encontrado")
        return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
