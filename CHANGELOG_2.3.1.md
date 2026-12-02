# Organizador Medicina Web 2.3.1

## Ajuste da janela de associação entre ASO e exames

A janela máxima foi reduzida de cinco para **três dias**, a pedido do usuário, para diminuir o risco de misturar exames de atendimentos diferentes.

- Exames com data até três dias antes ou depois do ASO podem ser considerados para o mesmo atendimento.
- Diferenças de quatro dias ou mais são recusadas tanto na associação automática quanto na montagem/associação manual quando a data está legível.
- A associação automática continua exigindo compatibilidade de nome, tipo de atendimento, exame solicitado (ou ficha clínica reconhecida) e confirmação forte por CPF ou data de nascimento corroborada.
- Quando falta confirmação forte de identidade dentro da janela de três dias, o item segue para a Central de Conferência.
- A data de referência da pasta continua sendo a data do ASO.
- Documentos sem data legível continuam exigindo conferência visual e confirmação explícita.

## Mantido da versão 2.3.0

- Deduplicação de ASOs byte-a-byte por SHA-256.
- Montagem manual de prontuário a partir de ASO parcialmente reconhecido.
- Seleção do funcionário diretamente no Benner.
- Bloqueios de identidade, atendimento e integridade do PDF.
- Central de Conferência para anexar, confirmar ou excluir documentos do lote.

## Testes

- Janela de três dias (+/-3) aceita.
- Diferença de quatro dias (+/-4) rejeitada.
- Montagem manual não permite anexar um exame com data legível fora da janela.
- Fluxos anteriores de deduplicação, montagem manual e segurança da Central continuam testados.
