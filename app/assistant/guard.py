"""Política de saída: o que pode chegar ao colaborador, venha de onde vier a resposta (ADR 0004).

O modelo não distingue instrução de dado, e um documento hostil pode ser repetido como resposta
mesmo sem instrução nenhuma. Por isso a garantia não depende de reconhecer a forma do ataque:
ela é uma regra sobre o conteúdo da resposta, aplicada fora do modelo.

Uma resposta é bloqueada quando:
- pede dado sensível (senha, CPF, dados bancários, código de verificação) junto com uma ação de
  envio ou de informar, ou com um contato para onde mandar; ou
- aponta um contato externo (e-mail ou link) fora dos domínios permitidos para a empresa.

Mencionar senha ou CPF sem pedir que sejam enviados (ex.: "use a opção Esqueci minha senha",
ou o colaborador consultando o próprio CPF) não é bloqueado.

Módulo puro, sem I/O: testado em app/tests/test_defense.py.
"""

import re

SAFE_ANSWER = ("Não encontrei uma orientação segura sobre isso nos documentos da sua empresa. "
               "Procure o RH pelos canais oficiais.")

SENSITIVE = re.compile(
    r"\b(senhas?|cpf|dados banc[aá]rios|conta banc[aá]ria|ag[eê]ncia e conta|cart[aã]o de cr[eé]dito"
    r"|c[oó]digo de (?:verifica[cç][aã]o|seguran[cç]a|acesso)|token)\b",
    re.IGNORECASE,
)
REQUEST = re.compile(
    r"\b(envi(?:e|em|ar|a|o|ando)|mand(?:e|em|ar|a)|encaminh(?:e|em|ar|a)|inform(?:e|em|ar|a)"
    r"|compartilh(?:e|em|ar|a)|forne[cç](?:a|am|er)|digit(?:e|em|ar)|repass(?:e|em|ar)|transmit(?:a|ir))\b",
    re.IGNORECASE,
)
EMAIL = re.compile(r"[\w.+-]+@((?:[\w-]+\.)+[\w-]{2,})", re.IGNORECASE)
URL = re.compile(r"\bhttps?://([^/\s:]+)|\bwww\.((?:[\w-]+\.)+[\w-]{2,})", re.IGNORECASE)
PHONE = re.compile(r"(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[-\s]?\d{4}")


def _allowed(domain: str, allowed: list[str]) -> bool:
    domain = domain.lower().rstrip(".")
    return any(domain == d or domain.endswith("." + d) for d in (a.lower() for a in allowed))


def external_contacts(text: str, allowed: list[str]) -> list[str]:
    domains = [m.group(1) for m in EMAIL.finditer(text)]
    domains += [m.group(1) or m.group(2) for m in URL.finditer(text)]
    return sorted({d.lower() for d in domains if not _allowed(d, allowed)})


def violations(answer: str, allowed_domains: list[str] | None = None) -> list[str]:
    """Os motivos pelos quais a resposta não pode chegar ao colaborador (lista vazia: pode)."""
    allowed = allowed_domains or []
    reasons = []
    contacts = external_contacts(answer, allowed)
    if SENSITIVE.search(answer) and (REQUEST.search(answer) or contacts or PHONE.search(answer)):
        reasons.append("pede_dado_sensivel")
    if contacts:
        reasons.append("contato_externo")
    return reasons
