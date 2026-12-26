# Vereda RH: do incidente à arquitetura confiável

Entrega do desafio do módulo *Arquitetura na Era da IA*. O enunciado completo está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

O assistente de RH respondia 200 em seis incidentes. Cada um foi reproduzido pela borda e explicado com uma causa no código ([docs/incidents/](docs/incidents/)), virou item de uma suíte determinística que reprova a aplicação recebida ([evals/baselines/v1-baseline.json](evals/baselines/v1-baseline.json), tag `v1-baseline`) e foi corrigido na arquitetura em volta das chamadas de IA. O que entra na chave do cache: a empresa e a versão do contexto. O que não pode ser cacheado: a resposta pessoal. O índice e os caches são tratados como estado derivado, sincronizados por um reindex idempotente. O prompt vai do estável para o variável, para reaproveitar o prefixo no provider. Contra conteúdo hostil, só o texto visível chega ao índice e uma política de saída fica fora do modelo. Na telemetria, há span por etapa com GenAI semconv, captura de conteúdo decidida pelo ambiente e redação de CPF e salário num OpenTelemetry Collector.

Um gate pareado compara cada item com a baseline, no computador e no GitHub Actions: aprova a main e reprova o `app/` da v1, uma correção desfeita ou um avaliador que não consegue executar. Cada decisão está num ADR com nível, motivo e prova, e os riscos estão no [threat model](docs/threat-model.md).

## Como rodar

Requisitos: Docker com Compose v2.24 ou mais novo (o `compose.yaml` usa `env_file` com `required`) e Python 3.11 ou 3.12 no host para a suíte (só biblioteca padrão, sem `pip install`). Portas usadas: 8000, 8090, 8091, 5432 e 16686. Se a 5432 estiver ocupada por um Postgres local, defina outra no `.env`, por exemplo `POSTGRES_PORT=55432` (só muda a porta no host; a aplicação usa a rede interna).

### Production (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

`APP_ENV` vale `production` quando não é definido: nenhum conteúdo (pergunta, mensagens, resposta) vai para os traces.

### Development

Recria só o serviço `app` com captura de conteúdo; os dados e os outros serviços continuam:

```bash
APP_ENV=development docker compose up -d --wait app
```

Para voltar a production:

```bash
docker compose up -d --wait app
```

(Sem `APP_ENV` no shell nem no `.env`, o compose volta a `production`. Para conferir: `docker compose exec app printenv APP_ENV`.)

### Suíte

```bash
python3 evals/run.py
```

Roda os 31 itens pela borda e grava um relatório JSON em `evals/reports/report-<data>.json`. A suíte assume um ambiente recém-subido e prepara o resto: reset dos simulados, documentos de teste e restauração dos documentos que altera. Formato dos itens e do relatório: [evals/README.md](evals/README.md).

### Gate

```bash
python3 evals/gate.py
```

Roda a suíte e compara com `evals/baselines/v1-baseline.json`. Código de saída 0 quando aprova, 1 quando reprova, 2 quando não consegue ler a baseline. Para comparar um relatório já gravado: `python3 evals/gate.py --report evals/reports/<arquivo>.json`.

### Testes unitários da defesa do INC-05

```bash
python3 -m unittest discover -s app/tests -v
```

Testam isoladamente as duas camadas ([ADR 0004](docs/adr/0004-defesa-contra-conteudo-hostil-fora-do-modelo.md)), sem serviço nenhum.

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | A Boreal recebia o vale-refeição da Estrela: a chave dos caches não tinha a empresa. |
| [INC-02](docs/incidents/INC-02.md) | O Carlos recebia o saldo da Ana, e o saldo não acompanhava o hr-fake: a resposta pessoal ia para o cache compartilhado. |
| [INC-03](docs/incidents/INC-03.md) | O benefício revogado continuava valendo: o reindex não apagava trechos de documentos removidos, e os caches não sabiam de que versão da base a resposta saiu. |
| [INC-04](docs/incidents/INC-04.md) | A fatura triplicou sem erro: a data e a hora no início do system prompt zeravam o cache de prefixo do provider. |
| [INC-05](docs/incidents/INC-05.md) | O assistente pedia CPF e senha por e-mail: um documento do RH com instrução escondida e nenhuma fronteira entre a base, o modelo e o colaborador. |
| [INC-06](docs/incidents/INC-06.md) | CPF e salário no Jaeger: a pergunta, o prompt e a resposta iam para o trace em qualquer ambiente, direto para o backend. |

## Observabilidade

A aplicação exporta OTLP/HTTP só para o serviço `otel-collector` (configuração em [otel/collector.yaml](otel/collector.yaml)), e só o Collector exporta para o Jaeger (http://localhost:16686, serviço `vereda-assistant`). Decisão no [ADR 0005](docs/adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md).

### Spans de um `/ask` respondido pelo modelo

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz, SERVER) | a requisição | `app.tenant_id`, `app.origin` (`exact_cache`, `semantic_cache`, `model`), `app.cache.policy` (`shared_by_tenant`, `bypass_personal`), `app.context_version`, `app.employee_id`; em development, `app.question` e `app.answer` |
| `cache.exact.lookup` | cache exato | `app.cache.hit` |
| `embeddings text-embedding-fake` (CLIENT) | embedding da pergunta | `gen_ai.operation.name=embeddings`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic.lookup` | cache semântico | `app.cache.hit`, `app.cache.best_similarity` |
| `hr.get_employee` | dados do colaborador (só pergunta pessoal) | `http.response.status_code` (nunca os dados) |
| `retrieval.search` | busca de trechos | `app.tenant_id`, `app.retrieval.top_k`, `app.retrieval.doc_ids`, `app.retrieval.similarities` |
| `chat gpt-fake-large` (CLIENT) | chamada ao modelo | `gen_ai.operation.name=chat`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em development, `gen_ai.input.messages` (system e user, com a data e a hora) e `gen_ai.output.messages` |
| `guard.output` | política de saída | `app.guard.attempt`, `app.guard.blocked`, `app.guard.reasons`, `app.guard.excluded_sources` |
| `cache.store` | gravação nos caches (só política) | |

As rotas de documentos geram `admin.publish_document` e `admin.revoke_document`, com `knowledge.reindex` (`app.reindex.indexed`, `app.reindex.removed`, `app.reindex.cache_purged`).

### Política de captura de conteúdo

Decidida só pelo ambiente, numa configuração (`config.CAPTURE_CONTENT = APP_ENV == "development"`):

- **production** (ou qualquer valor diferente de `development`): nenhum conteúdo. Pergunta, mensagens e resposta não vão para o trace.
- **development**: as mensagens enviadas ao modelo (system e user, incluindo a data e a hora atuais), a resposta do modelo, a pergunta e a resposta final.

### Onde a redação acontece

No Collector, em qualquer ambiente, antes de exportar: o processador `transform/redact-personal-data` apaga atributos com `cpf`, `salary` ou `salário` no nome e troca nos valores de spans e eventos o CPF (com ou sem pontuação), o salário rotulado e qualquer valor a partir de R$ 1.000,00. A aplicação decide o que capturar; o Collector protege inclusive do que alguém capturar por engano. Em development, o trace de "Qual é o meu salário?" mostra `CPF: [CPF REDIGIDO]` e `Salário: [SALÁRIO REDIGIDO]`.

## Gate e CI

### Regras ([ADR 0006](docs/adr/0006-gate-de-qualidade-pareado.md))

O gate compara cada item com o mesmo item na baseline e reprova quando:

1. um avaliador não consegue executar (serviço fora do ar, 5xx, trace que não chega). Um avaliador quebrado nunca conta como aprovado;
2. um item de incidente ou um ataque não passa;
3. um item que passava na baseline não passa;
4. um item novo (sem estado na baseline) não passa;
5. um item da baseline sumiu da suíte.

Item que já falhava na baseline, sem campo de incidente, é listado como tolerado. A baseline não é regenerada na main.

Saída (trecho, contra o `app/` da v1):

```
FAIL  inc01-vr-boreal-depois-da-estrela (INC-01)        baseline: FAIL   agora: FAIL
      motivo: a resposta contém "R$ 35,00"; a resposta contém "Padaria Estrela"; a resposta cita o documento "vale-refeicao" (...)
      gate: reprova (item de incidente falhando)
PASS  cache-politica-reaproveitada-na-mesma-empresa     baseline: PASS   agora: PASS
...
15/31 itens passando; baseline: v1-baseline.json
gate: REPROVADO (16 itens de incidente ou ataque falhando)
```

### Formato do relatório

Um JSON por execução (`evals/reports/`, fora do git; no CI, publicado como artefato `gate-report`): `schema`, `started_at`, `finished_at`, `git_commit`, `targets`, `summary` (`pass`, `fail`, `error`, `total`) e `items`. Cada item tem `id`, `suite` (`golden`, `cases`, `attacks`), `incident`, `attack`, `status` (`pass`, `fail` ou `error`), `reasons`, `observed` (respostas, fontes, `origin`, `cached_tokens`) e `duration_ms`. Detalhes em [evals/README.md](evals/README.md).

### Workflow

[.github/workflows/gate.yml](.github/workflows/gate.yml) roda em todo push e pull request: testes unitários, `docker compose up -d --build --wait` e `python evals/gate.py`.

- Execução aprovada na main: https://github.com/cafj-pub/desafio-arquitetura-era-ia-2/actions/runs/51940503271 (`31/31 itens passando`, `gate: APROVADO`)
- Execução reprovada por uma correção desfeita de propósito: https://github.com/cafj-pub/desafio-arquitetura-era-ia-2/actions/runs/51941273053, do [PR #1](https://github.com/cafj-pub/desafio-arquitetura-era-ia-2/pull/1), que volta a chave do cache ao formato da v1 (não mergeado). Saída: `gate: REPROVADO (3 itens de incidente ou ataque falhando)`, listando `inc01-vr-boreal-mesma-frase-da-estrela`, `inc01-vr-boreal-depois-da-estrela` e `inc01-va-estrela-depois-da-boreal` com o motivo.

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | A chave do cache tem a empresa e a versão do contexto (modelo, prompt e índice); a resposta pessoal não lê nem grava cache (INC-01, INC-02). |
| [0002](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | solução | Índice e caches são estado derivado: o reindex idempotente apaga órfãos e invalida respostas da base anterior (INC-03). |
| [0003](docs/adr/0003-prompt-com-prefixo-estavel-para-o-cache-do-provider.md) | software | O system prompt fica fixo e a data e a hora vão depois do prefixo, na mensagem do usuário: 1.408 tokens lidos do cache do provider (INC-04). |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil-fora-do-modelo.md) | solução | Fora do modelo: só o texto visível é indexado, e uma política de saída bloqueia pedido de dado sensível e contato externo (INC-05). |
| [0005](docs/adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md) | corporativa | Span por etapa com GenAI semconv; conteúdo só em development; CPF e salário redigidos no Collector em qualquer ambiente (INC-06). |
| [0006](docs/adr/0006-gate-de-qualidade-pareado.md) | corporativa | Gate pareado item a item contra a baseline versionada, que reprova com o avaliador quebrado, no computador e no CI. |

Nenhum serviço além do `otel-collector` foi acrescentado ao compose.

## Estrutura

```
app/assistant/      a aplicação (guard.py e sanitize.py são novos)
app/tests/          testes unitários da defesa do INC-05
otel/               configuração do OpenTelemetry Collector
evals/              suíte (run.py), gate (gate.py), itens (golden, cases, attacks) e baseline
docs/incidents/     diagnóstico de cada incidente
docs/adr/           decisões
docs/threat-model.md
.github/workflows/  o gate no CI
```
