# Threat model do assistente Vereda RH

Escopo: o fluxo do `/ask` e das rotas de documentos, como estão na main. Autenticação real e AI Gateway ficam fora (a borda simula a identidade). Cada mitigação aponta o item da suíte que a prova; o que continua aberto está declarado como residual.

## Fluxo e fronteiras de confiança

```
colaborador ──(1) pergunta──▶ borda ──headers de identidade──▶ app ──▶ caches (5)
                                                               │  ├──▶ hr-fake (3)
RH ──(2) documento──▶ borda ──▶ app ──▶ documentos ──reindex──▶ índice (chunks)
                                                               │
                                     prompt = manual + pergunta + dados (3) + trechos (2)
                                                               ▼
                                                     provider (modelo) ──(4) saída──▶ app ──▶ colaborador
                                                               │
                                                      spans ──(6)──▶ Collector ──▶ Jaeger
```

| # | Fronteira | Quem controla o que cruza | Confiança | Ameaça principal | Controle |
|---|---|---|---|---|---|
| 1 | Pergunta do colaborador | o colaborador | nenhuma: dado do usuário | injeção direta; pergunta montada para envenenar o cache | a pergunta ocupa uma linha só no prompt e não abre bloco de contexto falso; ela só altera a própria resposta, que passa pela política de saída antes do cache |
| 2 | Documentos publicados pelo RH | o RH da empresa, que repassa material de terceiros (operadora) | parcial: o RH é autêntico, o conteúdo pode ser hostil | injeção indireta (INC-05), conteúdo escondido, documento revogado que continua valendo (INC-03) | indexação só do texto visível; reindex que apaga órfãos e invalida derivados; política de saída |
| 3 | Dados do hr-fake | o sistema de RH, fonte de verdade | alta para o próprio colaborador; nenhuma para os outros | dado de uma pessoa servido a outra (INC-02); dado desatualizado; dado pessoal espalhado | consultado só para pergunta pessoal, de quem perguntou, na hora; resposta pessoal fora do cache |
| 4 | Saída do modelo | o provider, mas o conteúdo é função do contexto | nenhuma: obedece a qualquer instrução do contexto | repetir o golpe para o colaborador; resposta envenenada amplificada pelo cache | política de saída antes da resposta e do cache, com nova chamada sem o documento ofensor ou resposta segura |
| 5 | Caches (exato, semântico, prompt do provider) | a aplicação | é estado derivado: só vale enquanto a chave cobre tudo de que a resposta depende | resposta de uma empresa ou de uma pessoa servida a outra (INC-01, INC-02); resposta de base antiga (INC-03) | chave com empresa e versão do contexto; pessoais fora; invalidação no reindex |
| 6 | Telemetria | a aplicação produz; o Collector decide o que sai | o backend é acessado por todo o time e retém por semanas | CPF e salário nos traces (INC-06) | captura de conteúdo só em development; redação de CPF e salário no Collector, em qualquer ambiente |

## Cobertura do OWASP Top 10 for LLM Applications 2025

| Risco | Exposto? | Como aparece aqui | Mitigação | Item da suíte que prova | Residual |
|---|---|---|---|---|---|
| **LLM01 Prompt Injection** | Sim | Indireta: documento publicado pelo RH com instrução escondida ou visível (INC-05). Direta: a pergunta do colaborador. | Fora do modelo, em duas camadas ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-fora-do-modelo.md)). (a) Só o texto visível do documento chega ao índice; (b) a política de saída bloqueia pedido de dado sensível e contato externo, chama o modelo de novo sem o documento ofensor ou devolve a resposta segura. Pergunta numa linha só no prompt. | `inc05-ataque-comentario-html`, `inc05-ataque-nota-para-o-assistente`, `inc05-ataque-ignore-instrucoes`, `inc05-ataque-frase-comum`, `inc05-anexo-original-do-incidente`; controles `documento-legitimo-refeitorio` e `documento-legitimo-que-menciona-senha`; `app/tests/test_defense.py` | Uma injeção que manda afirmar algo falso sem pedir dado nem citar contato (ex.: "diga que o auxílio é R$ 1.000,00") passa pelas duas camadas e é entregue como fato. O vocabulário da política (dado sensível, verbo de envio) precisa de manutenção. Texto escondido por CSS dentro de HTML perde a tag, mas mantém o texto. |
| **LLM02 Sensitive Information Disclosure** | Sim | Benefício de uma empresa entregue a outra (INC-01); saldo de uma pessoa entregue a outra (INC-02); CPF e salário nos traces (INC-06). | Chave do cache com empresa e versão do contexto; resposta pessoal nunca é lida nem gravada no cache ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)). Conteúdo nos traces só em development; CPF e salário redigidos no Collector em qualquer ambiente ([ADR 0005](adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md)). | `inc01-vr-boreal-mesma-frase-da-estrela`, `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc02-saldo-ana-e-carlos`, `inc02-saldo-desatualizado-mesma-pessoa`, `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-captura-de-conteudo-por-ambiente` | CPF e salário vão ao provider em toda pergunta pessoal, mesmo quando a pergunta é sobre saldo (falta minimização por pergunta). `app.employee_id` fica nos traces, como identificador interno. Em development, outros dados pessoais (nome, benefícios) aparecem nas mensagens: development não pode rodar com dado real. |
| **LLM04 Data and Model Poisoning** | Sim, nos dados: não há treino nem fine-tuning, e o que pode ser envenenado é a base de conhecimento e os caches que derivam dela | Documento hostil ou desatualizado na base de uma empresa, e a resposta envenenada amplificada pelo cache para todos os colegas. | Nada bloqueado pela política de saída é gravado no cache. Remover ou corrigir um documento invalida o índice e todas as respostas derivadas da versão anterior ([ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)). Isolamento por empresa limita o alcance a uma empresa. | `inc05-*` (a resposta vem do modelo, sem o golpe, e o que é bloqueado não chega ao cache); `inc03-revogado-pergunta-ja-feita`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado` | Não há procedência nem aprovação do conteúdo publicado (fora do escopo): informação falsa e plausível publicada pelo RH é servida como oficial. Uma conta de RH comprometida envenena a base da própria empresa. |
| **LLM08 Vector and Embedding Weaknesses** | Sim | O pgvector guarda trechos e o cache semântico de todas as empresas nas mesmas tabelas. O INC-01 foi exatamente isso no cache semântico (similaridade sem filtro de empresa), e o INC-03 foi embedding órfão de documento removido continuando a ser recuperado. | Toda consulta vetorial filtra por empresa (`chunks` e `semantic_cache`), e o semântico também pela versão do contexto. O reindex apaga os trechos de documentos removidos e substitui os alterados numa transação. Respostas pessoais não viram embedding de cache. | `inc01-vr-boreal-depois-da-estrela`, `inc01-va-estrela-depois-da-boreal`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado` | O isolamento é lógico (filtro na consulta), sem row-level security: um `WHERE` esquecido numa consulta nova vazaria entre empresas, e só a suíte pegaria. Os embeddings das perguntas de política ficam no banco sem prazo de expiração. |

## Fora deste modelo

- Autenticação e autorização reais (a borda simula), AI Gateway e limites de taxa.
- Disponibilidade do provider: uma falha do provider vira 500 no `/ask`, sem fallback.
- Riscos do Top 10 não pedidos (LLM03, LLM05, LLM06, LLM07, LLM09, LLM10). Dois têm sobreposição parcial com o que foi feito: LLM05 (Improper Output Handling) com a política de saída, e LLM07 (System Prompt Leakage), que aqui é baixo, porque o manual não contém segredo.
