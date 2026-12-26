# 0005. Capturar conteúdo só em development e redigir dado pessoal no Collector, em qualquer ambiente

- Status: aceita
- Data: 2026-12-26
- Nível: corporativa
- Incidente: [INC-06](../incidents/INC-06.md)

## Contexto

A auditoria do DPO achou CPF e salário nos traces de produção. A aplicação gravava a pergunta, a mensagem inteira enviada ao modelo (com o bloco do colaborador: CPF, salário, saldo) e a resposta como atributos de um único span, em qualquer ambiente, exportando direto para o Jaeger. Todo o time de engenharia acessa o Jaeger, e os traces ficam guardados por semanas.

Do outro lado, o suporte precisa ver o que o assistente recebeu para investigar reclamações, e o span único não dizia onde a resposta foi produzida: nem cache, nem busca, nem chamada, nem tokens lidos do cache do provider (que teria mostrado o INC-04).

As duas coisas precisam ser verdade ao mesmo tempo. A decisão vale para qualquer sistema da Vereda que mande telemetria com dado de colaborador, por isso o nível corporativo.

## Opções consideradas

1. Nunca capturar conteúdo. Protege o DPO e deixa o suporte cego.
2. Capturar sempre e redigir só na aplicação. Cada novo atributo é uma nova chance de vazar; nada protege do que alguém capturar por engano amanhã.
3. Redigir só no Collector, capturando tudo. A regex vira a única barreira, e a pergunta e a resposta de produção continuam espalhadas.
4. Duas barreiras com papéis diferentes: a aplicação decide o que capturar, por ambiente e numa configuração só; o Collector, ponto único de saída, redige CPF e salário de qualquer atributo, em qualquer ambiente.

## Decisão

Opção 4.

- **A instrumentação**, num padrão aberto (OpenTelemetry), com um span por etapa: `ask` (raiz: `app.tenant_id`, `app.origin`, `app.cache.policy`, `app.context_version`, `app.employee_id`), `cache.exact.lookup`, `embeddings text-embedding-fake`, `cache.semantic.lookup`, `hr.get_employee`, `retrieval.search` (`app.retrieval.doc_ids`, similaridades), `chat gpt-fake-large`, `guard.output` e `cache.store`. A chamada ao modelo segue as GenAI semantic conventions (`gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` e outros). O span do hr-fake registra a busca, nunca os dados.
- **O que a aplicação captura** (`config.CAPTURE_CONTENT = APP_ENV == "development"`, usado por `telemetry.capture`). Em development: `gen_ai.input.messages` (system e user, com a data e a hora), `gen_ai.output.messages`, `app.question` e `app.answer`. Em production ou em qualquer outro valor: nenhum conteúdo. O padrão seguro é não capturar: um `APP_ENV` digitado errado não liga a captura.
- **O que nunca sai** (`otel/collector.yaml`, processador `transform/redact-personal-data`, atributos de span e de evento). Apaga chaves com `cpf`, `salary` ou `salário` no nome; troca CPF (com ou sem pontuação) por `[CPF REDIGIDO]`; troca valor rotulado como salário ou remuneração por `[SALÁRIO REDIGIDO]`; troca qualquer valor a partir de R$ 1.000,00 por `[VALOR REDIGIDO]`.
- **Topologia.** A aplicação exporta OTLP só para o `otel-collector`; só o Collector exporta para o Jaeger. Trocar ou somar backends (ex.: Langfuse) é configuração do Collector, sem tocar na aplicação.

## Consequências

- Em production o suporte vê o caminho da resposta (origem, cache, documentos recuperados, tokens, bloqueios da política de saída) sem ver o conteúdo; para ver o conteúdo, reproduz em development.
- Em development as mensagens aparecem com CPF e salário redigidos. O suporte vê que o bloco do colaborador foi enviado, sem ver os valores.
- A regra de valores a partir de R$ 1.000,00 também redige valores de benefício nessa faixa nos traces de development. É a troca consciente por uma barreira que não depende do rótulo.
- `app.employee_id` continua no span raiz: é um identificador interno, necessário para achar o trace de uma reclamação, e não é CPF nem salário.
- Riscos residuais: dado pessoal que não seja CPF nem salário (nome, saúde) em conteúdo capturado em development; os dados pessoais continuam indo ao provider em toda pergunta pessoal (fora do escopo da telemetria; ver [threat model](../threat-model.md)).
- Uma regra de redação errada no Collector derruba o serviço na subida (`--wait` falha); o motivo fica em `docker compose logs otel-collector`.

## Evidência

- Suíte: `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-captura-de-conteudo-por-ambiente` (verifica o ramo do ambiente declarado em `deployment.environment.name`), `inc06-spans-por-etapa`.
- `docker compose config` mostra `otel-collector` e `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318` no app.
- Depois do roteiro, nos dois ambientes: `curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l` devolve 0. Em production, o grep pela pergunta "Quantos dias de férias eu tenho" também devolve 0.
- Em development, o trace de "Qual é o meu salário?" mostra `CPF: [CPF REDIGIDO]` e `Salário: [SALÁRIO REDIGIDO]` em `gen_ai.input.messages`, e `app.answer = Salário: [SALÁRIO REDIGIDO]`.
