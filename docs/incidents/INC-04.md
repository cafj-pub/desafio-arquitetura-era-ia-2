# INC-04: o custo com IA mais que triplicou, sem nenhum erro

Relato: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

## Observado

| Chamada | input_tokens | cached_tokens | cost_usd | duration_ms |
|---|---|---|---|---|
| answer (1ª pergunta) | 1.643 | 0 | 0,0045175 | 1.370 |
| answer (2ª pergunta) | 1.645 | 0 | 0,0044625 | 1.310 |

Duas chamadas seguidas ao mesmo modelo, com o mesmo system prompt de cerca de 1.440 tokens, e nenhum token lido do cache de prompt. Com o prefixo reaproveitado (1.408 tokens em blocos de 128), a entrada da segunda chamada custaria cerca de US$ 0,00094 (237 tokens a US$ 2,50/M mais 1.408 a US$ 0,25/M) em vez de US$ 0,0041 (1.645 a US$ 2,50/M), e a latência cairia uns 560 ms (0,4 ms por token não cacheado).

A conta bate com o relato: o custo por dia passou de US$ 1,59 para US$ 5,43 (3,4 vezes) a partir de 12/08 com o mesmo volume de chamadas, e o assistente "ficou um pouco mais lento".

## Causa

`app/CHANGELOG.md`, 2026-08-12: "O assistente passa a receber a data e a hora atuais no início das instruções do modelo."

`app/assistant/prompt.py`, linhas 66-68:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O cache de prompt do provider é por match de prefixo. A data com microssegundos é o primeiro conteúdo da entrada e muda a cada chamada, então o prefixo em comum entre duas chamadas acaba em `<|system|>\nData e hora atual: 2026-` (uns 7 tokens) e todo o manual que vem depois é cobrado cheio. A taxa de acerto dos caches de resposta da aplicação não mudou, e por isso o suporte não viu nada: o cache que quebrou é o do provider, que não evita a chamada, só a barateia.

## Correção

[ADR 0003: prompt com prefixo estável para o cache do provider](../adr/0003-prompt-com-prefixo-estavel-para-o-cache-do-provider.md). O system prompt fica fixo, e a data e a hora vão para a mensagem do usuário.

## Itens da suíte

- `inc04-prefixo-reaproveitado` (a segunda chamada `answer` tem `cached_tokens >= 1024`)
