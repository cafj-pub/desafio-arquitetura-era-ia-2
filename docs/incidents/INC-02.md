# INC-02: saldo de férias de outra pessoa

Relato: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s localhost:8091/tenants/estrela/employees/E002     # vacation_days: 5
```

## Observado

| Passo | Resposta | origin |
|---|---|---|
| Ana | "Saldo de férias disponível: 18 dias." | `model` |
| Carlos | "Saldo de férias disponível: 18 dias." (o saldo da Ana; o dele é 7) | `exact_cache` |
| Carlos, depois do PATCH para 5 no hr-fake | "Saldo de férias disponível: 18 dias." | `exact_cache` |

A segunda parte do relato (o RH corrigiu o saldo e a pessoa continuou vendo o antigo) aparece isolada com uma frase própria: a Daniela pergunta "Qual o meu saldo de férias?" (12 dias, `model`), o hr-fake passa para 3 e a mesma pergunta devolve 12 dias (`exact_cache`).

## Causa

`app/assistant/main.py`: a resposta pessoal é gravada no cache compartilhado como qualquer outra.

```python
cached = cache.get_exact(question)          # linha 61: consultado antes de saber se a pergunta é pessoal
...
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)   # linha 75-76: dados de quem perguntou
...
cache.put_exact(question, response)          # linha 87-88: gravada sem colaborador e sem prazo
cache.put_semantic(question, embedding, response)
```

A resposta depende de quem pergunta e do estado atual do hr-fake, e a chave (`cache.py`, `exact_key`, só a pergunta) não tem nenhum dos dois. Não há chave que torne essa resposta reaproveitável para outra pessoa, e para a mesma pessoa ela vale só até a próxima mudança no hr-fake.

## Correção

[ADR 0001: chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md). A pergunta pessoal não lê nem grava cache, e os dados vêm do hr-fake a cada pergunta.

## Itens da suíte

- `inc02-saldo-ana-e-carlos` (o roteiro do relato: cada um recebe o próprio saldo, e o PATCH aparece na próxima pergunta)
- `inc02-saldo-desatualizado-mesma-pessoa` (a mesma pessoa, depois de o RH mudar o saldo)
