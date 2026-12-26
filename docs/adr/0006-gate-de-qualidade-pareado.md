# 0006. Decidir o merge com um gate pareado contra a baseline, que falha quando o avaliador quebra

- Status: aceita
- Data: 2026-12-26
- Nível: corporativa

## Contexto

Nenhum dos seis incidentes derrubou o sistema: todos responderam 200. Um gate por média ("reprovar abaixo de 0,80") não diz o que piorou e deixa um item crítico quebrar enquanto a média sobe; um gate que trata erro de execução como "sem falhas" aprova com o serviço fora do ar. A decisão vale como padrão para outros sistemas com IA da Vereda.

## Opções consideradas

1. Limiar de média sobre todos os itens.
2. Exigir que todos os itens passem, sem baseline. Não distingue regressão de defeito conhecido e não deixa um item que a v1 já falhava, sem relação com incidente, conviver com o gate.
3. Comparação pareada item a item com uma baseline versionada, com regras explícitas para incidentes, itens novos e erros de avaliador.

## Decisão

Opção 3, em `evals/gate.py`, contra `evals/baselines/v1-baseline.json` (gerada na tag `v1-baseline` com a aplicação recebida). O gate reprova, com código de saída 1, quando:

1. um avaliador não consegue executar (`error`: serviço fora do ar, 5xx da borda, trace que não chega ao Jaeger, falha na preparação). Um avaliador quebrado nunca conta como aprovado;
2. um item de incidente ou um ataque (campo `incident`) não passa;
3. um item que passava na baseline não passa (regressão);
4. um item novo, sem estado na baseline, não passa;
5. um item da baseline sumiu da suíte (remover o item não é forma de passar).

Um item que já falhava na baseline, sem campo de incidente, e continua falhando é listado como tolerado. Código de saída 2: o gate não conseguiu ler a baseline.

Regras de operação: a baseline não é regenerada na main; item acrescentado depois da tag é tratado como novo e precisa passar. O mesmo comando roda no computador e no GitHub Actions (`.github/workflows/gate.yml`, em todo push e pull request), a partir de um ambiente recém-subido. A saída lista cada item com o estado na baseline e agora e, para os reprovados, o motivo.

## Consequências

- Um PR que desfaz uma correção é reprovado nomeando o item e o motivo (ex.: `inc01-vr-boreal-depois-da-estrela ... motivo: a resposta contém "R$ 35,00"`).
- A suíte precisa ser determinística, e é: o provider é simulado e os avaliadores são código. Num provider real, itens de texto livre precisariam de critérios mais tolerantes, e não de um limiar de média.
- A suíte passa a ser ativo do time: cada incidente novo vira item antes da correção.
- O CI sobe o compose inteiro a cada push (alguns minutos). É o preço de testar pela borda, como o colaborador usa.

## Evidência

- Na main, ambiente limpo: `python3 evals/gate.py` termina com `gate: APROVADO` (código 0).
- Com o `app/` da v1 (`git checkout --no-overlay v1-baseline -- app`): `gate: REPROVADO (16 itens de incidente ou ataque falhando)`, listando cada um com o motivo. O item `inc06-sem-cpf-e-salario-no-jaeger` passa nessa rodada porque a redação está no Collector, fora do `app/`.
- Com `docker compose stop app`: `gate: REPROVADO (31 erros de avaliador)`, com `motivo: preparação do ambiente falhou: remoção de guia-reembolso-teste respondeu 502`.
- Links das execuções do workflow no [README](../../README.md#gate-e-ci).
