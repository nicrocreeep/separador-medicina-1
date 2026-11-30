# Organizador Medicina Web 2.0.1

## Correção: associação de laudos com diferença de um dia

- A regra anterior exigia igualdade exata entre a data do ASO e a data do laudo.
- Agora, a diferença de exatamente um dia pode ser apresentada como candidata à conferência manual.
- Para aparecer como candidata, o sistema exige: nome completo compatível, mesmo tipo de atendimento, exame marcado no ASO e confirmação de identidade por CPF explícito compatível ou data de nascimento corroborada por outro documento do mesmo atendimento e da data do ASO.
- A associação não é aprovada automaticamente. A interface mostra o ASO, a data do laudo e o arquivo; o usuário precisa marcar a confirmação.
- Sem confirmação, ou se houver outros bloqueios, o pacote continua em `PENDENTES_CONFERENCIA`.
- A nova versão do índice de pendências guarda a data de nascimento extraída; índices antigos são reprocessados na primeira consulta por causa da mudança de esquema.
- A regra também é utilizada no fluxo de complementação de pendências com ASOs.

## Arquivos alterados

- `app.py`: adiciona controles de confirmação manual e exibe as divergências na revisão/relatório.
- `modules/engine.py`: adiciona a tolerância controlada de um dia, a extração/correlação da data de nascimento e o estado de aprovação.
- `tests/test_engine.py`: adiciona testes para aprovação manual e rejeição quando falta confirmação de identidade.
- `README.md`, `VALIDACAO_E_LIMITES.md` e `DEPLOY_CHECKLIST.md`: documentação atualizada.

## Validação

- `python -m py_compile app.py modules/engine.py modules/web_utils.py`: aprovado.
- `pytest -q`: 8 testes aprovados.
- O OCR real no Streamlit Cloud e a execução ponta a ponta com os documentos do ambiente da empresa ainda precisam ser validados no deploy.
