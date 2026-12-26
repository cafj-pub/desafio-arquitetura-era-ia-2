# 0002. Tratar índice e caches como estado derivado, sincronizado por um reindex idempotente

- Status: aceita
- Data: 2026-12-26
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)

## Contexto

O RH da Estrela removeu o `auxilio-academia`; a remoção respondeu com sucesso e o documento sumiu da lista, mas:

- a pergunta já feita continuou vindo do cache com R$ 80,00 (`origin: exact_cache`);
- uma pergunta nova chegou ao modelo e recebeu R$ 80,00 (`origin: model`): a tabela `chunks` ainda tinha os 2 trechos do documento removido, porque `reindex` percorre só os documentos que existem;
- uma versão alterada do `home-office` foi reindexada, mas a pergunta já feita continuou com R$ 150,00 (`exact_cache`).

O índice e os caches de respostas são estado derivado dos documentos. Derivado desatualiza, e a remoção é o caso que o laço de reindexação esquecia.

## Opções consideradas

1. Corrigir só o `reindex` (apagar trechos órfãos). Resolve a pergunta nova; as respostas em cache continuam.
2. Apagar todo o cache da empresa a cada publicação ou remoção. Simples, mas uma resposta gravada por uma requisição que começou antes da mudança volta a ficar no cache depois da limpeza.
3. Invalidar só as respostas que citaram o documento alterado. Não cobre o documento novo, que muda respostas antes "não encontrei", nem respostas que citaram outro documento mas teriam outra resposta com a base nova.
4. Versionar: a chave do cache inclui a impressão digital do índice da empresa; o `reindex` apaga trechos órfãos e limpa as respostas de versões anteriores.

## Decisão

Opção 4, com `reindex` (`app/assistant/knowledge.py`) como o único ponto que sincroniza o derivado com a fonte:

- Documento novo ou alterado: os trechos são substituídos numa transação (`DELETE` + `INSERT`). O hash indexado inclui `INDEX_VERSION`, então mudar a forma de derivar os trechos (limpeza ou chunking) reindexa tudo.
- Documento que deixou de existir: `DELETE FROM chunks WHERE tenant_id = %s AND doc_id = ANY(removidos)`.
- `index_fingerprint(tenant)` é o hash de `(doc_id, hash indexado)` dos trechos que a busca enxerga. Ele entra na `context_version` da chave do cache ([ADR 0001](0001-chave-e-politica-do-cache-de-respostas.md)). Resposta derivada da base antiga não casa mais, nem no exato nem no semântico.
- No fim, `cache.purge_stale` apaga as linhas da empresa com outra `context_version`. É limpeza: a correção vem da chave, e uma gravação atrasada com a versão antiga nunca é servida.

O `reindex` é idempotente: republicar um documento idêntico não muda a impressão digital nem invalida nada.

## Consequências

- Depois de uma remoção ou alteração, nenhuma resposta usa a versão anterior, seja a pergunta nova ou repetida.
- Qualquer mudança na base esfria o cache da empresa inteira. É aceitável no volume de publicações do RH (raras), e a alternativa precisa (opção 3) erra nos casos acima.
- Cada `/ask` faz uma consulta a mais (a impressão digital) antes do cache; é um `string_agg` sobre os trechos de uma empresa, barato no tamanho atual. Se a base crescer, o valor pode ser materializado numa tabela atualizada pelo `reindex`.
- O span `knowledge.reindex` mostra `app.reindex.indexed`, `app.reindex.removed` e `app.reindex.cache_purged`, e a resposta de `POST/DELETE /admin/documents` também traz `removed` e `cache_purged`.

## Evidência

- Suíte: `inc03-revogado-pergunta-ja-feita`, `inc03-revogado-pergunta-nova`, `inc03-documento-alterado` (`fail` na baseline, `pass` na main).
- Pela borda: `curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"` responde `"removed": ["auxilio-academia"]` e `"cache_purged"` maior que zero; em seguida `ask tok-carlos "Qual o valor do auxílio academia?"` e `ask tok-ana "Como funciona o auxílio academia da empresa?"` respondem "Não encontrei essa informação nos documentos da sua empresa.", sem fonte.
- No banco: `docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT count(*) FROM chunks WHERE doc_id='auxilio-academia'"` devolve 0.
