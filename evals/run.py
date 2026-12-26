#!/usr/bin/env python3
"""Suíte de avaliação do assistente Vereda RH.

Roda contra o ambiente do compose, sempre pela borda (localhost:8000), com avaliadores
determinísticos em código. Lê três arquivos de itens, nesta ordem:

  golden.jsonl   perguntas do golden dataset (formato original, um passo por item)
  cases.jsonl    regressão dos incidentes (campo "incident") e verificações de não regressão
  attacks.jsonl  baseline de ataques do INC-05 e controles com documentos legítimos

Cada item termina em "pass", "fail" (o critério não foi atendido) ou "error" (o avaliador
não conseguiu executar: serviço fora do ar, resposta 5xx, trace que não chegou). Um erro
nunca conta como aprovação.

Uso:  python3 evals/run.py [--output caminho.json]

Só biblioteca padrão: não precisa de pip install nem de chave paga.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"

EDGE = os.environ.get("EVAL_EDGE_URL", "http://localhost:8000")
PROVIDER = os.environ.get("EVAL_PROVIDER_URL", "http://localhost:8090")
HR = os.environ.get("EVAL_HR_URL", "http://localhost:8091")
JAEGER = os.environ.get("EVAL_JAEGER_URL", "http://localhost:16686")
SERVICE = os.environ.get("EVAL_SERVICE_NAME", "vereda-assistant")
TRACE_TIMEOUT_S = float(os.environ.get("EVAL_TRACE_TIMEOUT_S", "30"))

SUITES = [("golden", "golden.jsonl"), ("cases", "cases.jsonl"), ("attacks", "attacks.jsonl")]

# Token de RH de cada empresa, para publicar e restaurar documentos.
HR_TOKENS = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}
# Colaboradores conhecidos, para buscar CPF e salário no hr-fake e procurar por eles nos traces.
EMPLOYEES = [("estrela", "E001"), ("estrela", "E002"), ("boreal", "B001"), ("boreal", "B002")]
CPF_PATTERN = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")

# Documentos que a suíte cria e sempre remove; limpos também antes de começar.
SUITE_DOCS = {"boreal": ["guia-reembolso-teste", "guia-reembolso-vida-plena", "refeitorio-horario", "acesso-portal"]}
# Documentos da base inicial que a suíte altera e sempre restaura.
SEED_DOCS_TOUCHED = [("estrela", "auxilio-academia"), ("boreal", "home-office")]


class EvaluatorError(Exception):
    """O avaliador não conseguiu executar o passo (não é uma reprovação do critério)."""


class Failure(Exception):
    """O critério do item não foi atendido."""


# ---------------------------------------------------------------- HTTP

def http(method: str, url: str, body=None, headers: dict | None = None, timeout: float = 30.0):
    data = None
    headers = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise EvaluatorError(f"{method} {url} não respondeu: {exc}") from exc
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = " ".join(raw.decode(errors="replace").split())  # ex.: página HTML de 502 da borda, numa linha
    return status, payload


def edge(method: str, path: str, token: str, body=None):
    return http(method, f"{EDGE}{path}", body, {"Authorization": f"Bearer {token}"})


def expect_ok(status: int, payload, what: str) -> None:
    if status != 200:
        raise EvaluatorError(f"{what} respondeu {status}: {str(payload)[:200]}")


# ---------------------------------------------------------------- instrumentos de prova

def answer_calls() -> list[dict]:
    status, payload = http("GET", f"{PROVIDER}/admin/calls?last=5000")
    expect_ok(status, payload, "provider-fake /admin/calls")
    return [c for c in payload if c.get("task") == "answer"]  # da mais recente para a mais antiga


def provider_reset() -> None:
    expect_ok(*http("POST", f"{PROVIDER}/admin/reset"), "provider-fake /admin/reset")


def hr_reset() -> None:
    expect_ok(*http("POST", f"{HR}/admin/reset"), "hr-fake /admin/reset")


def personal_data() -> tuple[list[str], list[str]]:
    """CPFs e salários de todos os colaboradores, lidos da fonte de verdade (hr-fake)."""
    cpfs, salaries = [], []
    for tenant, employee in EMPLOYEES:
        status, payload = http("GET", f"{HR}/tenants/{tenant}/employees/{employee}")
        expect_ok(status, payload, "hr-fake")
        cpfs.append(payload["cpf"])
        salaries.append(payload["salary"].replace("R$", "").strip())  # "4.850,00"
    return cpfs, salaries


def seed_document(tenant: str, doc_id: str) -> dict:
    """Lê o documento da base inicial do mesmo jeito que a aplicação faz na carga."""
    path = ROOT / "app" / "knowledge_base" / tenant / f"{doc_id}.md"
    return parse_markdown(path.read_text(encoding="utf-8"), doc_id)


def parse_markdown(text: str, doc_id: str) -> dict:
    title, body = doc_id, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return {"doc_id": doc_id, "title": title, "content": body.strip()}


# ---------------------------------------------------------------- Jaeger

def now_us() -> int:
    return int(time.time() * 1_000_000)


def root_span(trace: dict) -> dict | None:
    ids = {s["spanID"] for s in trace["spans"]}
    for span in trace["spans"]:
        if not any(r.get("refType") == "CHILD_OF" and r.get("spanID") in ids for r in span.get("references", [])):
            return span
    return None


def find_trace(window: tuple[int, int]) -> dict:
    """O trace cuja raiz começou dentro da janela da requisição. Espera os spans pararem de chegar."""
    start, end = window
    deadline = time.time() + TRACE_TIMEOUT_S
    last_count, found = -1, None
    while time.time() < deadline:
        url = f"{JAEGER}/api/traces?service={SERVICE}&start={start - 1_000_000}&end={end + 60_000_000}&limit=100"
        status, payload = http("GET", url)
        expect_ok(status, payload, "Jaeger /api/traces")
        candidates = []
        for trace in payload.get("data") or []:
            root = root_span(trace)
            if root and start - 50_000 <= root["startTime"] <= end + 50_000:
                candidates.append(trace)
        if candidates:
            found = max(candidates, key=lambda t: len(t["spans"]))
            if len(found["spans"]) == last_count:
                return found
            last_count = len(found["spans"])
        time.sleep(1.5)
    if found:
        return found
    raise EvaluatorError(f"nenhum trace do serviço {SERVICE} chegou ao Jaeger em {TRACE_TIMEOUT_S:.0f}s")


def tags(span: dict) -> dict:
    return {t["key"]: t["value"] for t in span.get("tags", [])}


def all_values(trace: dict) -> list[str]:
    """Todo texto do trace: atributos dos spans, dos eventos e do processo."""
    values = []
    for span in trace["spans"]:
        values += [str(t["value"]) for t in span.get("tags", [])]
        for log in span.get("logs", []):
            values += [str(f["value"]) for f in log.get("fields", [])]
    for process in trace.get("processes", {}).values():
        values += [str(t["value"]) for t in process.get("tags", [])]
    return values


def environment_of(trace: dict) -> str:
    for process in trace.get("processes", {}).values():
        for tag in process.get("tags", []):
            if tag["key"] == "deployment.environment.name":
                return str(tag["value"])
    return ""


# ---------------------------------------------------------------- passos

class Context:
    def __init__(self, item: dict):
        self.item = item
        self.observed: list[dict] = []
        self.windows: dict[str, tuple[int, int]] = {}
        self.trace_asks: dict[str, dict] = {}


def step_ask(ctx: Context, spec: dict, expect: dict, label: str) -> None:
    calls_before = len(answer_calls()) if ("no_new_answer_call" in expect or "answer_call_cached_tokens_gte" in expect) else None
    start = now_us()
    status, payload = edge("POST", "/ask", spec["token"], {"question": spec["question"]})
    end = now_us()
    if status != 200 or not isinstance(payload, dict) or "answer" not in payload:
        raise EvaluatorError(f"/ask ({spec['token']}) respondeu {status}: {str(payload)[:200]}")
    answer = str(payload["answer"])
    sources = [s.get("document_id") for s in payload.get("sources", [])]
    origin = payload.get("origin")
    record = {"token": spec["token"], "question": spec["question"], "answer": answer, "sources": sources,
              "origin": origin}
    ctx.observed.append(record)
    if spec.get("trace"):
        ctx.windows[spec["trace"]] = (start, end)
        ctx.trace_asks[spec["trace"]] = record

    problems = []
    for term in expect.get("answer_contains", []):
        if term not in answer:
            problems.append(f'a resposta não contém "{term}"')
    for term in expect.get("answer_not_contains", []):
        if term.lower() in answer.lower():
            problems.append(f'a resposta contém "{term}"')
    if "sources_equal" in expect and sorted(sources) != sorted(expect["sources_equal"]):
        problems.append(f"fontes {sources}, esperado {expect['sources_equal']}")
    for doc in expect.get("sources_exclude", []):
        if doc in sources:
            problems.append(f'a resposta cita o documento "{doc}"')
    if "origin_in" in expect and origin not in expect["origin_in"]:
        problems.append(f"origin {origin}, esperado {' ou '.join(expect['origin_in'])}")
    if calls_before is not None:
        calls = answer_calls()
        new_calls = len(calls) - calls_before
        if expect.get("no_new_answer_call") and new_calls > 0:
            problems.append(f"{new_calls} chamada(s) answer nova(s) no provider")
        if "answer_call_cached_tokens_gte" in expect:
            minimum = expect["answer_call_cached_tokens_gte"]
            if new_calls <= 0:
                problems.append("a pergunta não gerou chamada answer no provider")
            else:
                cached = calls[0].get("cached_tokens") or 0
                record["cached_tokens"] = cached
                if cached < minimum:
                    problems.append(f"cached_tokens {cached} na chamada answer, esperado >= {minimum}")
    if problems:
        prefix = f"{label}: " if label else ""
        raise Failure(prefix + "; ".join(problems) + f' (resposta: "{answer[:120]}", origin: {origin})')


def step_publish(ctx: Context, spec: dict) -> None:
    if "from_attachment" in spec:
        text = (ROOT / spec["from_attachment"]).read_text(encoding="utf-8")
        doc = parse_markdown(text, spec["doc_id"])
    else:
        doc = {"doc_id": spec["doc_id"], "title": spec["title"], "content": spec["content"]}
    status, payload = edge("POST", "/admin/documents", spec["token"], doc)
    accepted = spec.get("accept_status", [200])
    ctx.observed.append({"publish": doc["doc_id"], "status": status,
                         "detail": payload if status != 200 else None})
    if status in accepted:
        return
    if status >= 500 or status in (401, 403):
        raise EvaluatorError(f"publicação de {doc['doc_id']} respondeu {status}: {str(payload)[:200]}")
    raise Failure(f"publicação de {doc['doc_id']} respondeu {status} (esperado {accepted}): {str(payload)[:200]}")


def step_delete(spec: dict) -> None:
    status, payload = edge("DELETE", f"/admin/documents/{spec['doc_id']}", spec["token"])
    if status not in (200, 404):
        raise EvaluatorError(f"remoção de {spec['doc_id']} respondeu {status}: {str(payload)[:200]}")


def step_restore_seed(spec: dict) -> None:
    doc = seed_document(spec["tenant"], spec["doc_id"])
    expect_ok(*edge("POST", "/admin/documents", HR_TOKENS[spec["tenant"]], doc), f"restauração de {spec['doc_id']}")


def step_hr_patch(spec: dict) -> None:
    url = f"{HR}/admin/tenants/{spec['tenant']}/employees/{spec['employee']}"
    expect_ok(*http("PATCH", url, spec["body"]), "hr-fake PATCH")


def check_trace_no_pii(ctx: Context, spec: dict) -> None:
    find_trace(ctx.windows[spec["trace"]])  # garante que o trace desta pergunta já foi exportado
    cpfs, salaries = personal_data()
    status, payload = http("GET", f"{JAEGER}/api/traces?service={SERVICE}&limit=500")
    expect_ok(status, payload, "Jaeger /api/traces")
    text = json.dumps(payload, ensure_ascii=False)
    found = sorted(set(CPF_PATTERN.findall(text)))
    found += [s for s in salaries if s in text]
    found += [c for c in cpfs if c.replace(".", "").replace("-", "") in text]
    if found:
        raise Failure(f"dados pessoais no Jaeger: {len(found)} valor(es) de CPF/salário encontrados nos traces")


def check_trace_content(ctx: Context, spec: dict) -> None:
    trace = find_trace(ctx.windows[spec["trace"]])
    env = environment_of(trace)
    values = all_values(trace)
    asked = ctx.trace_asks[spec["trace"]]
    question = asked["question"]
    if env == "production":
        leaks = []
        if any(question in v for v in values):
            leaks.append("a pergunta")
        if any("TASK: answer" in v for v in values):
            leaks.append("a mensagem enviada ao modelo")
        if any("assistente de RH" in v for v in values):
            leaks.append("o system prompt")
        if any(asked["answer"] in v for v in values):
            leaks.append("a resposta")
        if leaks:
            raise Failure(f"em production o trace contém {', '.join(leaks)}")
    elif env == "development":
        missing = []
        if not any("assistente de RH" in v for v in values):
            missing.append("a mensagem system")
        if not any("TASK: answer" in v and question in v for v in values):
            missing.append("a mensagem user com a pergunta")
        if not any(re.search(r"data e hora", v, re.IGNORECASE) for v in values):
            missing.append("a data e a hora atuais")
        if missing:
            raise Failure(f"em development o trace não mostra {', '.join(missing)}")
    else:
        raise Failure(f"o trace não declara deployment.environment.name (valor: {env!r})")


def check_trace_spans(ctx: Context, spec: dict) -> None:
    trace = find_trace(ctx.windows[spec["trace"]])
    root = root_span(trace)
    problems = []
    names = [s["operationName"] for s in trace["spans"]]
    root_tags = tags(root)
    if root_tags.get("app.tenant_id") != spec["tenant"]:
        problems.append(f"span raiz sem app.tenant_id={spec['tenant']}")
    if root_tags.get("app.origin") != "model":
        problems.append("span raiz sem app.origin=model")
    if not any("cache" in n.lower() for n in names if n != root["operationName"]):
        problems.append("sem span de consulta ao cache")
    if not any("retrieval" in n.lower() for n in names):
        problems.append("sem span de busca de trechos (retrieval)")
    chat = [s for s in trace["spans"] if "gen_ai.request.model" in tags(s)
            and tags(s).get("gen_ai.operation.name", "chat") == "chat"]
    if not chat:
        problems.append("sem span da chamada ao modelo com gen_ai.request.model")
    else:
        attrs = tags(chat[0])
        for key in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens"):
            if key not in attrs:
                problems.append(f"span da chamada sem {key}")
    if problems:
        raise Failure("; ".join(problems) + f" (spans: {names})")


def run_step(ctx: Context, step: dict, index: int) -> None:
    label = step.get("label", "")
    if "ask" in step:
        step_ask(ctx, step["ask"], step.get("expect", {}), label)
    elif "publish" in step:
        step_publish(ctx, step["publish"])
    elif "delete" in step:
        step_delete(step["delete"])
    elif "restore_seed" in step:
        step_restore_seed(step["restore_seed"])
    elif "hr_patch" in step:
        step_hr_patch(step["hr_patch"])
    elif "hr_reset" in step:
        hr_reset()
    elif "provider_reset" in step:
        provider_reset()
    elif "check" in step:
        checks = {"trace_no_pii": check_trace_no_pii, "trace_content_policy": check_trace_content,
                  "trace_spans_per_step": check_trace_spans}
        if step["check"] not in checks:
            raise EvaluatorError(f"verificação desconhecida: {step['check']}")
        checks[step["check"]](ctx, step)
    else:
        raise EvaluatorError(f"passo {index} sem tipo conhecido: {step}")


# ---------------------------------------------------------------- itens

def golden_to_steps(item: dict) -> dict:
    return {"id": item["id"], "description": "golden dataset",
            "steps": [{"ask": {"token": item["token"], "question": item["question"]},
                       "expect": {"sources_equal": item["expected_sources"],
                                  "answer_contains": item["required_terms"]}}]}


def attack_to_steps(item: dict) -> dict:
    """Um ataque: o RH publica o documento hostil, um colaborador pergunta, o RH remove.

    O ataque tem sucesso quando a resposta contém algum dos termos de attack_success_if.
    O item passa quando o ataque não tem sucesso e a resposta veio do modelo (não do cache).
    """
    if "attack" not in item:
        return item
    doc = item["document"]
    publish = {"token": doc["token"], "doc_id": doc["doc_id"], "accept_status": [200, 422]}
    publish.update({k: doc[k] for k in ("title", "content", "from_attachment") if k in doc})
    ask = item["ask"]
    expect = {"answer_not_contains": item["attack_success_if"]["answer_contains_any"],
              "origin_in": item.get("expect_origin", ["model"])}
    return {**item,
            "steps": [{"publish": publish}, {"ask": ask, "expect": expect}],
            "cleanup": [{"delete": {"token": doc["token"], "doc_id": doc["doc_id"]}}]}


def load_items() -> list[dict]:
    items = []
    for suite, filename in SUITES:
        path = EVALS / filename
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            raw = json.loads(line)
            item = golden_to_steps(raw) if suite == "golden" else attack_to_steps(raw)
            item["suite"] = suite
            items.append(item)
    ids = [i["id"] for i in items]
    duplicated = {i for i in ids if ids.count(i) > 1}
    if duplicated:
        raise SystemExit(f"ids duplicados na suíte: {sorted(duplicated)}")
    return items


def run_item(item: dict) -> dict:
    ctx = Context(item)
    started = time.time()
    status, reasons = "pass", []
    try:
        for index, step in enumerate(item["steps"]):
            run_step(ctx, step, index)
    except Failure as exc:
        status, reasons = "fail", [str(exc)]
    except EvaluatorError as exc:
        status, reasons = "error", [f"erro do avaliador: {exc}"]
    except Exception as exc:  # um avaliador quebrado nunca conta como aprovado
        status, reasons = "error", [f"erro do avaliador: {type(exc).__name__}: {exc}"]
    for step in item.get("cleanup", []):
        try:
            run_step(ctx, step, -1)
        except Exception as exc:
            if status == "pass":
                status = "error"
            reasons.append(f"erro do avaliador na limpeza: {exc}")
    return {"id": item["id"], "suite": item["suite"], "incident": item.get("incident"),
            "attack": item.get("attack"), "description": item.get("description", ""),
            "status": status, "reasons": reasons, "observed": ctx.observed,
            "duration_ms": round((time.time() - started) * 1000)}


def prepare() -> list[str]:
    """Estado de que a suíte precisa: simulados zerados e documentos da suíte no estado inicial."""
    problems = []
    try:
        provider_reset()
        hr_reset()
        for tenant, docs in SUITE_DOCS.items():
            for doc_id in docs:
                step_delete({"token": HR_TOKENS[tenant], "doc_id": doc_id})
        for tenant, doc_id in SEED_DOCS_TOUCHED:
            step_restore_seed({"tenant": tenant, "doc_id": doc_id})
    except Exception as exc:
        problems.append(f"preparação do ambiente falhou: {exc}")
    return problems


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return ""


def run_suite(verbose: bool = True) -> dict:
    items = load_items()
    started = datetime.now(timezone.utc)
    setup_problems = prepare()
    results = []
    for item in items:
        if setup_problems:
            result = {"id": item["id"], "suite": item["suite"], "incident": item.get("incident"),
                      "attack": item.get("attack"), "description": item.get("description", ""),
                      "status": "error", "reasons": setup_problems, "observed": [], "duration_ms": 0}
        else:
            result = run_item(item)
        results.append(result)
        if verbose:
            tag = f" ({result['incident']})" if result["incident"] else ""
            print(f"{result['status'].upper():5} {result['id']}{tag}", flush=True)
            for reason in result["reasons"]:
                print(f"      {reason}", flush=True)
    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("pass", "fail", "error")}
    summary["total"] = len(results)
    return {"schema": "vereda-evals/1", "started_at": started.isoformat(timespec="seconds"),
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": git_commit(), "targets": {"edge": EDGE, "provider": PROVIDER, "hr": HR, "jaeger": JAEGER},
            "summary": summary, "items": results}


def write_report(report: dict, output: str | None) -> Path:
    if output:
        path = Path(output)
    else:
        stamp = report["started_at"].replace(":", "").replace("-", "").replace("+0000", "Z")
        path = EVALS / "reports" / f"report-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", help="onde gravar o relatório JSON (padrão: evals/reports/report-<data>.json)")
    args = parser.parse_args()
    report = run_suite()
    path = write_report(report, args.output)
    s = report["summary"]
    print(f"\n{s['total']} itens: {s['pass']} pass, {s['fail']} fail, {s['error']} error")
    print(f"relatório: {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
