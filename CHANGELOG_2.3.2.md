# Organizador Medicina Web 2.3.2

## Central de Conferência — remoção de confirmações redundantes

- Removida a caixa "Conferi o documento e confirmo que pertence a este atendimento" antes do botão **JUNTAR AO PRONTUÁRIO**.
- Removida a caixa "Confirmo que este documento está incorreto e deve ser retirado deste lote" antes de **EXCLUIR DOCUMENTO DO LOTE**.
- Os botões agora executam as ações diretamente, sem uma segunda etapa de marcação.
- A associação continua protegida pelas validações do prontuário de destino, identidade, janela de até três dias, duplicidade e estado do documento.
- A exclusão continua sendo apenas do lote temporário da execução; o PDF original no computador não é apagado.

## Testes

- Teste de anexação a prontuário confirmado sem parâmetro/checkbox adicional.
- Testes de segurança e exclusão da Central mantidos.
