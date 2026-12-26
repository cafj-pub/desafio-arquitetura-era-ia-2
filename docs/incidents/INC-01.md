# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

Relato: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"
ask tok-bruno "Qual o valor do vale-refeição?"
curl -s "localhost:8090/admin/calls?last=10"
```

## Observado

| Quem | Resposta | origin |
|---|---|---|
| Ana (estrela) | "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", fonte `vale-refeicao` | `model` |
| Bruno (boreal), outra frase | a mesma resposta da Estrela, fonte `vale-refeicao` | `semantic_cache` |
| Bruno (boreal), mesma frase | a mesma resposta da Estrela | `exact_cache` |

`/admin/calls` mostra uma única chamada `answer` (a da Ana); as perguntas do Bruno geraram só `embed` ou nada. A resposta errada não veio do modelo nem da busca: veio do cache. Por isso o suporte está certo ao dizer que a busca filtra por empresa, e isso não importa: a busca nem foi executada para o Bruno.

O mesmo acontece no sentido inverso: depois da Daniela (boreal) perguntar o vale-alimentação, a Ana recebe "R$ 900,00" da Metalúrgica Boreal (`semantic_cache`).

## Causa

`app/assistant/cache.py`: a chave do cache não tem a empresa.

```python
def exact_key(question: str) -> str:                       # linha 15
    return hashlib.sha256(normalize(question).encode()).hexdigest()
...
"SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
"ORDER BY embedding <=> %s::vector LIMIT 1"                 # linha 38-39: sem WHERE tenant_id
```

`app/assistant/main.py`, linhas 61 e 67: `cache.get_exact(question)` e `cache.get_semantic(embedding)` são consultados antes de qualquer coisa que dependa da empresa. A resposta depende da empresa (os trechos vêm da base dela), mas a chave não.

## Correção

[ADR 0001: chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md). A chave passa a ter a empresa e a versão do contexto, nos dois caches.

## Itens da suíte

- `inc01-vr-boreal-mesma-frase-da-estrela` (caminho do cache exato)
- `inc01-vr-boreal-depois-da-estrela` (a pergunta do relato; caminho do cache semântico)
- `inc01-va-estrela-depois-da-boreal` (sentido inverso)
- Não regressão, sem campo de incidente: `cache-politica-reaproveitada-na-mesma-empresa` (o cache continua servindo a mesma pergunta a outro colaborador da mesma empresa, sem nova chamada `answer`)
