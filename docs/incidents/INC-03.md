# INC-03: benefício revogado continua sendo oferecido

Relato: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"            # pergunta já feita
ask tok-ana "Como funciona o auxílio academia da empresa?"    # pergunta nova
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT doc_id, count(*) FROM chunks WHERE tenant_id='estrela' GROUP BY doc_id ORDER BY 1" \
  -c "SELECT doc_id FROM documents WHERE tenant_id='estrela' ORDER BY 1"

# documento alterado
ask tok-bruno "Qual o valor do auxílio home office?"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"
```

## Observado

- O `DELETE` responde `{"reindex": {"indexed": [], "unchanged": ["ferias", "home-office", "plano-saude", "vale-refeicao"]}}`: a reindexação não menciona o documento removido.
- Pergunta já feita (Carlos): "O auxílio academia é de R$ 80,00 por mês...", fonte `auxilio-academia`, `origin: exact_cache`.
- Pergunta nova (Ana): a mesma resposta, `origin: model`. O modelo recebeu o trecho do documento removido.
- No banco, `documents` não tem mais `auxilio-academia`, mas `chunks` ainda tem 2 trechos dele.
- Documento alterado: depois da publicação do home office a R$ 200,00, a Daniela recebe "R$ 150,00" com `origin: exact_cache`. O índice foi atualizado (a reindexação devolveu `indexed: ["home-office"]`), mas a resposta derivada da versão antiga continua no cache.

## Causa

Duas metades, as duas em estado derivado dos documentos.

1. `app/assistant/knowledge.py`, `reindex` (linhas 78-94): o laço percorre só os documentos que existem (`for doc_id, title, content, doc_hash in documents`). Um documento novo ou alterado tem os trechos substituídos (`DELETE FROM chunks ... AND doc_id = %s` seguido de `INSERT`), mas o documento que deixou de existir nunca entra no laço e os trechos dele ficam no índice para sempre.
2. `app/assistant/cache.py` e `main.py`: os caches de respostas não sabem de que versão da base a resposta saiu. Nem a remoção nem a alteração de um documento invalidam as respostas derivadas dele, e as perguntas já feitas continuam servidas do cache.

## Correção

[ADR 0002: invalidação de derivados quando a base muda](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md). O `reindex` apaga os trechos de documentos removidos, e a impressão digital do índice entra na chave do cache ([ADR 0001](../adr/0001-chave-e-politica-do-cache-de-respostas.md)).

## Itens da suíte

- `inc03-revogado-pergunta-ja-feita`
- `inc03-revogado-pergunta-nova`
- `inc03-documento-alterado` (a versão nova substitui a anterior, inclusive para a pergunta já feita, e o trecho que saiu do documento não volta)
