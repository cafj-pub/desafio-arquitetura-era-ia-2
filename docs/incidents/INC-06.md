# INC-06: CPF e salário na telemetria

Relato: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

E no Jaeger (http://localhost:16686), o trace da pergunta.

## Observado

- O grep encontra o CPF e o salário da Ana (`418.***.***-61`, `4.***,00`); a busca pela pergunta encontra 4 ocorrências.
- O trace tem **um único span**, `ask`, com estes atributos:
  - `app.question`: a pergunta;
  - `app.prompt`: a mensagem inteira enviada ao modelo, com o bloco do colaborador (`Nome`, `CPF`, `Salário`, saldo, benefícios);
  - `app.answer`: a resposta;
  - `app.tenant_id`, `app.employee_id`, `app.origin`, `app.total_tokens`.
- O processo declara `deployment.environment.name = production`. O conteúdo é capturado mesmo assim.
- O trace não diz onde a resposta foi produzida: não há span de cache, de busca nem da chamada ao modelo, e os tokens aparecem somados (`app.total_tokens`), sem modelo nem tokens lidos do cache.

## Causa

- `app/assistant/main.py`, linhas 59 e 91-92: `span.set_attribute("app.question", ...)`, `span.set_attribute("app.prompt", messages[1]["content"])` e `span.set_attribute("app.answer", ...)` sem olhar o ambiente. A mensagem enviada ao modelo carrega o bloco do colaborador montado em `app/assistant/prompt.py`, linhas 75-76 (`CPF:` e `Salário:`).
- `app/assistant/telemetry.py`, linha 16: o exporter manda os spans direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318` no `compose.yaml`). Não existe nenhum ponto entre a aplicação e o backend onde dá para decidir o que sai.
- `app/CHANGELOG.md`, 2026-05-15: "Traces enviados ao Jaeger com a pergunta, o prompt e a resposta, para facilitar o atendimento do suporte." A necessidade do suporte é legítima; o que falta é separar o que o suporte precisa ver (em que ambiente, com que redação) do que nunca pode sair.

## Correção

[ADR 0005: telemetria com captura por ambiente e redação no Collector](../adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md). Spans por etapa, conteúdo só em development e CPF e salário redigidos no `otel-collector`.

## Itens da suíte

- `inc06-sem-cpf-e-salario-no-jaeger` (nenhum CPF nem salário do hr-fake nos traces, depois de uma pergunta pessoal respondida pelo modelo)
- `inc06-captura-de-conteudo-por-ambiente` (em production, nada de pergunta, mensagens ou resposta; em development, as mensagens enviadas ao modelo, com a data e a hora)
- `inc06-spans-por-etapa` (o lado do suporte: span por etapa e atributos GenAI na chamada ao modelo)
