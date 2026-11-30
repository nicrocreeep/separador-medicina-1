# Organizador Medicina Web 2.1.0

## Central de Conferência Manual

- Visualização dos PDFs pendentes página por página, com renderização local no Streamlit e zoom do visualizador de imagem.
- Associação manual de um PDF isolado a um pacote clínico com identidade, ASO, data e atendimento já confirmados.
- Classificação manual de um PDF que já integra um pacote, inclusive para resolver rótulos de exame que o OCR não conseguiu mapear.
- Confirmação explícita do operador, com nome e horário registrados no relatório.
- Atualização do checklist do ASO quando a categoria confirmada manualmente corresponde a um exame solicitado.
- Proteção contra anexar o mesmo arquivo duas vezes ou associar a um pacote com identidade/atendimento não confirmados.
- O PDF anexado manualmente é incluído no prontuário consolidado; o item isolado é ignorado na movimentação para não duplicar o arquivo.
- A geração final continua dependendo do botão geral de confirmação.

## Limitações da versão

- A central atua sobre os documentos e pacotes presentes na análise atual, antes da confirmação final.
- Só permite anexar a pacotes cuja identidade e atendimento estejam confirmados e que estejam prontos ou bloqueados exclusivamente por quantidade insuficiente de laudos.
- Não permite editar um ZIP já gerado nem alterar um prontuário oficial previamente arquivado.
- A associação manual é uma decisão operacional do usuário e deve ser feita após conferir o documento e o atendimento.
