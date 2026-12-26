# 0003. Montar o prompt do mais estável para o mais variável, com a data depois do prefixo

- Status: aceita
- Data: 2026-12-26
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)

## Contexto

Em 12/08 o assistente passou a receber a data e a hora atuais "no início das instruções do modelo" (`app/CHANGELOG.md`). O custo por dia foi de US$ 1,59 para US$ 5,43 (3,4 vezes) com o mesmo volume de chamadas, sem nenhum erro.

O cache de prompt do provider é por match de prefixo: a partir de 1.024 tokens em comum com uma chamada recente, a entrada repetida custa 10% do preço. O system prompt tem cerca de 1.440 tokens e é idêntico em toda chamada, mas começava com `Data e hora atual: <ISO com microssegundos>`. O prefixo comum acabava no ano, e `/admin/calls` mostrou `cached_tokens = 0` em duas chamadas seguidas (entrada de 1.645 tokens cobrada cheia, US$ 0,0041).

Restrição: a feature de 12/08 continua, e o modelo segue recebendo a data e a hora em toda chamada.

## Opções consideradas

1. Tirar a data. Viola a restrição.
2. Arredondar a data (por dia ou por hora) no início do system prompt. O cache volta, mas quebra a cada virada de período e o modelo perde a hora atual.
3. Manter o system prompt fixo e mover tudo o que muda por chamada (pergunta, data e hora, empresa, contexto) para a mensagem do usuário, depois do prefixo compartilhado.

## Decisão

Opção 3, em `app/assistant/prompt.py`. `system_prompt()` devolve só o manual, idêntico em toda chamada. A mensagem do usuário segue a ordem `TASK`, `QUESTION`, `DATA E HORA ATUAL`, `EMPRESA`, `CONTEXT`. O provider ignora as linhas entre `QUESTION:` e `CONTEXT:`, e o manual passou a dizer onde a data está. A regra que fica para quem mexer no prompt: conteúdo variável nunca antes de conteúdo estável. `PROMPT_VERSION` muda junto com o prompt e invalida as respostas em cache derivadas do prompt anterior ([ADR 0001](0001-chave-e-politica-do-cache-de-respostas.md)).

Junto, a pergunta passa a ocupar uma linha só no prompt: uma quebra de linha na pergunta abriria um bloco `CONTEXT:` falso (ver [threat model](../threat-model.md)).

A conta, para a segunda de duas chamadas seguidas: prefixo comum de cerca de 1.440 tokens, arredondado para 1.408 em blocos de 128. Entrada de 1.645 tokens: (237 × 2,50 + 1.408 × 0,25) / 1M = US$ 0,00094, contra US$ 0,0041 antes, cerca de 77% a menos na entrada. A latência cai uns 560 ms (0,4 ms por token não cacheado).

## Consequências

- Chamadas seguidas ao modelo leem cerca de 1.400 tokens do cache do provider, inclusive entre empresas e colaboradores diferentes: o prefixo é o manual, igual para todos.
- O ganho depende de o manual continuar acima de 1.024 tokens e de nada variável entrar antes dele. Para vigiar: `gen_ai.usage.cache_read.input_tokens` no span da chamada (deveria ficar perto de 1.408) e `cached_tokens` em `/admin/calls`.
- O cache do provider dura 5 minutos; em horários de pouco tráfego a primeira chamada paga cheio.

## Evidência

- Suíte: `inc04-prefixo-reaproveitado` (`fail` na baseline com `cached_tokens 0`; `pass` na main com `cached_tokens 1408`).
- Pela borda: `curl -s -X POST localhost:8090/admin/reset`, duas perguntas novas da Daniela e `curl -s "localhost:8090/admin/calls?last=10"`: a chamada `answer` mais recente tem `cached_tokens: 1408`.
- Em development (README, Como rodar), o span `chat gpt-fake-large` traz `gen_ai.input.messages` com a linha `DATA E HORA ATUAL: 2026-...` na mensagem do usuário.
