# Organizador Medicina Web 2.3.0

## Associação de exames dentro de uma janela de 5 dias

- Exames com data até cinco dias antes ou depois do ASO podem ser associados ao mesmo atendimento.
- Associação automática exige nome completo compatível, mesmo tipo de atendimento, correspondência com exame solicitado (ou ficha clínica reconhecida) e CPF ou data de nascimento corroborada.
- A data-base da pasta/prontuário continua sendo a data do ASO.
- Sem confirmação forte de identidade, a correspondência na janela de cinco dias vira candidata à Central.
- Diferença superior a cinco dias não é automaticamente associada e é bloqueada também no fluxo manual quando a data está legível.
- Atendimento ambíguo com mais de um ASO concorrente não é escolhido automaticamente.

## Deduplicação de ASOs

- ASOs byte-a-byte idênticos são agrupados por SHA-256 antes de criar as âncoras.
- Duplicatas são listadas no relatório e incluídas no controle de fontes do pacote.

## Montagem manual a partir de ASO

- A Central identifica ASOs isolados com reconhecimento parcial.
- Permite pré-visualizar o ASO, selecionar o funcionário diretamente no Benner, definir atendimento e data e escolher laudos/documentos para consolidar.
- A construção manual utiliza a rotina normal de montagem do prontuário e geração da cópia independente do ASO.
- PDFs com data mais de cinco dias distante são filtrados da seleção e rejeitados no backend se a UI for contornada.
- Documentos já selecionados manualmente não são movidos individualmente outra vez.

## Central — bloqueio apenas por quantidade

- Depois de aprovar manualmente uma diferença de data de até cinco dias, se restar somente o bloqueio de quantidade mínima de laudos, o item passa a ser resolvível na Central.
- O usuário pode anexar outro PDF compatível ao pacote ou confirmar manualmente o conjunto visualizado.
- Bloqueios de identidade, data não aprovada ou atendimento não são liberados por esta exceção.

## Testes

- Testes para janela de cinco dias (+/-5) e rejeição de seis dias.
- Teste de deduplicação SHA-256 de ASO.
- Testes para criação manual de pacote, confirmação explícita e bloqueio acima de cinco dias.
- Teste para manter pacote com bloqueio exclusivo de quantidade disponível na Central.
