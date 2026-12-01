# Organizador Medicina Web 2.1.3

## Central de Conferência — pacotes UPSEG bloqueados

- Incluída seção para pacotes UPSEG bloqueados pela regra de quantidade mínima de laudos distintos.
- Exibe colaborador, atendimento, data, quantidade de laudos identificados e motivo do bloqueio.
- Permite pré-visualizar os PDFs originais do próprio pacote antes da confirmação geral.
- Não libera automaticamente pacotes com quantidade insuficiente; mantém os arquivos em PENDENTES_CONFERENCIA.
- O motivo estrutural fica separado dos alertas de checklist.

## Política do checklist

- Exames ausentes ou inconclusivos não bloqueiam a movimentação quando identidade, atendimento, data e associação estão seguros.
- O relatório final registra a situação como MOVIMENTADO COM RESSALVAS.
- O relatório inclui os exames não localizados e as correspondências inconclusivas.
- A tela diferencia pacotes prontos com ressalvas de pacotes que continuam bloqueados por outro motivo.

## Caso Miguel — lote de 01/12/2026

- O ZIP contém 2 PDFs para Miguel: 1 ASO e 1 laudo de hemograma.
- O checklist apontou audiometria e exame clínico como não localizados.
- O bloqueio que impediu a geração do prontuário foi a regra estrutural de mínimo de 2 laudos distintos, não o checklist.
- A nova seção permite visualizar os 2 PDFs dentro da revisão, mas não remove esse bloqueio automaticamente.

## Arquivos

- app.py
- modules/manual_review.py
- modules/engine.py (versão 2.1.3)
- tests/test_manual_review.py
