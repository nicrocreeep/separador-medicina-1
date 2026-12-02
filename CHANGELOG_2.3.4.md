# Organizador Medicina Web 2.3.4

## Exceção manual para exames fora da janela de 3 dias

- A associação automática de laudos continua limitada a até 3 dias antes/depois da data do ASO.
- Na Central de Conferência, é possível anexar manualmente um PDF com data fora dessa janela a um prontuário cuja identidade e atendimento estejam confirmados.
- A anexação fora da janela exige confirmação explícita, com aviso da diferença de dias.
- O relatório CSV registra o nome do documento, a data, a diferença em dias e o status **EXCEÇÃO MANUAL CONFIRMADA**.
- A montagem manual de pacote a partir de ASO também exibe os documentos fora da janela para seleção e exige uma confirmação separada.
- A exceção não altera os critérios de associação automática, nem ignora validações de identidade, duplicidade ou segurança de arquivos.

## Teste de regressão

- Sem confirmação, a Central rejeita a anexação manual fora da janela.
- Com confirmação explícita, o documento é anexado e a exceção aparece no relatório.
- Os testes da janela automática permanecem inalterados: diferença superior a 3 dias continua rejeitada pelo motor automático.
