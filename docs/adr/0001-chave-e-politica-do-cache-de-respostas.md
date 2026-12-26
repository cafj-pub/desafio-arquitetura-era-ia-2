# 0001. Incluir empresa e versão do contexto na chave do cache e não cachear respostas pessoais

- Status: aceita
- Data: 2026-12-26
- Nível: solução
- Incidentes: [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md)

## Contexto

O cache exato e o semântico eram consultados antes de qualquer etapa que dependa de quem pergunta, e a chave era só a pergunta (`cache.py`, `exact_key(question)`; o semântico sem `WHERE`). Dois fatos dos incidentes:

- INC-01: o Bruno (Boreal) recebeu o vale-refeição da Padaria Estrela com `origin: semantic_cache`. A busca filtra por empresa, mas nem rodou: a resposta veio do cache.
- INC-02: o Carlos recebeu o saldo da Ana (18 dias, `origin: exact_cache`), e depois de o RH mudar o saldo dele no hr-fake continuou recebendo 18.

Uma resposta só pode ser reaproveitada para quem ela seria a mesma. A resposta de política depende da empresa, da base de documentos dela, do modelo e do prompt. A resposta pessoal depende também de quem pergunta e do estado atual do hr-fake, que muda sem aviso à aplicação. Restrição do desafio: os dois caches continuam existindo e servindo o que pode ser reaproveitado (desligá-los devolveria o custo do INC-04).

## Opções consideradas

1. Desligar os caches. Resolve os dois incidentes e devolve a fatura; proibido pelas restrições.
2. Chave com a empresa só. Resolve o INC-01; o INC-02 continua (Ana e Carlos são da mesma empresa).
3. Chave com empresa e colaborador para tudo. Resolve INC-01 e a troca de pessoas do INC-02, mas mata o reaproveitamento de política entre colegas (o motivo do cache existir) e não resolve o saldo desatualizado.
4. Chave com empresa e versão do contexto para respostas de política; respostas pessoais fora do cache.
5. Cachear a resposta pessoal com chave por colaborador e hash dos dados do hr-fake. Exige consultar o hr-fake antes do cache em toda pergunta pessoal; economiza só a chamada ao modelo, guarda dado pessoal no banco e cria uma segunda forma de invalidar.

## Decisão

Opção 4. Em `app/assistant/cache.py`:

- A chave do cache exato é `sha256(tenant_id, context_version, pergunta normalizada)`; o semântico filtra `WHERE tenant_id = %s AND context_version = %s`. `context_version = sha256(modelo, PROMPT_VERSION, impressão digital do índice da empresa)`. A impressão digital do índice muda quando o RH publica, altera ou remove um documento ([ADR 0002](0002-invalidacao-de-derivados-quando-a-base-muda.md)).
- A política (`cache.policy`) é decidida antes de qualquer consulta: se a borda identificou um colaborador e a pergunta é pessoal (`hr.is_personal`), a política é `bypass_personal`. Nesse caso nenhum cache é lido nem gravado, e os dados vêm do hr-fake na hora. A leitura também é pulada: sem isso, uma pergunta pessoal poderia casar no semântico com uma resposta de política parecida.

A empresa entra explicitamente, mesmo que a impressão digital do índice hoje já seja diferente entre a Estrela e a Boreal. Essa diferença é acidente dos documentos, não garantia: duas empresas com a mesma base teriam a mesma versão. Por isso o PR de demonstração do gate, para desfazer de verdade a correção, volta a chave inteira ao formato da v1.

A data e a hora atuais não entram na chave: as respostas de política dos documentos não dependem delas, e um cache que esfria à meia-noite custaria mais do que protege. Ver Consequências.

## Consequências

- Uma resposta gerada para uma empresa nunca é servida a outra; uma resposta pessoal nunca é servida a outra pessoa nem fica desatualizada.
- A mesma pergunta de política, feita por outro colaborador da mesma empresa, continua vindo do cache sem chamar o provider.
- Toda pergunta pessoal chama o hr-fake e o modelo. É o custo da exatidão; o prefixo estável do [ADR 0003](0003-prompt-com-prefixo-estavel-para-o-cache-do-provider.md) barateia cada chamada.
- A classificação de "pessoal" continua sendo por palavras-chave (fora do escopo). Uma pergunta pessoal sem "eu/meu/minha" seria tratada como política e cacheada, mas sem os dados do colaborador no contexto, porque o hr-fake só é consultado quando a pergunta é pessoal. O erro possível é uma resposta genérica, não o dado de outra pessoa.
- Perguntas cuja resposta depende do dia (prazos relativos a hoje) podem ser servidas do cache em outro dia. Hoje nenhum documento tem esse tipo de regra; se aparecer, a data (em dias) entra na `context_version`.
- Para vigiar: o atributo `app.cache.policy` do span raiz e a proporção de `origin` por empresa.

## Evidência

- Suíte: `inc01-vr-boreal-mesma-frase-da-estrela`, `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc02-saldo-ana-e-carlos`, `inc02-saldo-desatualizado-mesma-pessoa` (todos `fail` na baseline, `pass` na main); `cache-politica-reaproveitada-na-mesma-empresa` (protegido pela comparação pareada).
- Pela borda: `ask tok-ana "Qual o valor do vale-refeição?"` e depois `ask tok-bruno "qual é o valor do vale-refeição?"` devolvem à Boreal "A Metalúrgica Boreal não oferece vale-refeição." (`origin: model`). `ask tok-carlos "Qual o valor do vale-refeição?"` vem com `origin: exact_cache`, e `/admin/calls` não registra chamada `answer` nova.
- No Jaeger: o span `ask` traz `app.cache.policy` (`shared_by_tenant` ou `bypass_personal`) e `app.context_version`; perguntas pessoais não têm spans `cache.*.lookup`.
