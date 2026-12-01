# Organizador Medicina Web 2.2.0

Aplicação Streamlit para processamento de documentos ocupacionais, identificação por Benner, agrupamento clínico UPSEG, checklist de exames, Central de Conferência e geração de dossiês ZIP.

## Fluxo de uso

1. Envie a planilha Benner atualizada e os PDFs ou ZIP com PDFs.
2. Clique em **ANALISAR DOCUMENTOS**.
3. Confira os resultados e alertas do checklist.
4. Use a **Central de Conferência** para resolver todos os itens não associados:
   - Visualize o PDF original, página por página.
   - Escolha o prontuário de destino e clique em **JUNTAR AO PRONTUÁRIO**; ou
   - Marque a confirmação e clique em **EXCLUIR DOCUMENTO DO LOTE**.
   - Pacotes UPSEG bloqueados exclusivamente pela quantidade mínima de laudos podem ser visualizados e confirmados manualmente.
   - Pacotes/documentos incorretos podem ser excluídos do lote.
5. Quando não houver itens aguardando decisão, clique em **CONFIRMAR E GERAR DOSSIÊS ZIP**.
6. Baixe o ZIP dos dossiês e o relatório CSV.

## Central de Conferência 2.2.0

- É o único ponto da aplicação para resolver documentos não associados.
- Não pede nome de quem conferiu.
- Não contém mais seção para reclassificar PDFs já incluídos em pacotes.
- Permite anexar um PDF pendente a um pacote clínico com identidade/atendimento confirmados.
- Permite excluir a cópia enviada nesta sessão do lote.
- Permite confirmar manualmente pacote UPSEG bloqueado somente pela quantidade mínima de laudos, desde que identidade, ASO, data e atendimento estejam confirmados e não exista bloqueio de data.
- A pré-visualização só é exibida antes da confirmação final. Depois da movimentação, a Central é encerrada para evitar tentar abrir caminhos temporários já movimentados.
- O botão final fica bloqueado enquanto existir qualquer item sem decisão.

## Checklist

Exames ausentes ou correspondências inconclusivas não bloqueiam a movimentação quando identidade e associação do pacote estão seguras. O prontuário é marcado como **MOVIMENTADO COM RESSALVAS** e o relatório lista os exames não localizados. Isso não significa que o prontuário esteja clinicamente completo.

## Exclusão manual

A opção **EXCLUIR DO LOTE** remove apenas a cópia temporária enviada ao aplicativo, no momento da confirmação final. Ela não apaga o arquivo original que permanece no computador do usuário. O documento excluído não entra no ZIP final.

## Arquivos e dados

- Código-fonte fica no GitHub.
- PDFs e planilhas enviados são processados na sessão do aplicativo.
- O aplicativo gera somente ZIP dos dossiês e relatório CSV; não gera ZIP separado de pendências/continuidade.
- Erros técnicos que deixarem PDFs na Entrada podem ser incluídos no ZIP principal em `ARQUIVOS_NAO_MOVIMENTADOS`, acompanhados do registro no relatório.
- Não coloque prontuários, planilhas Benner, bancos operacionais ou relatórios reais no repositório GitHub.

## Testes

Execute localmente:

```bash
python -m compileall -q app.py modules tests
python -m unittest discover -s tests -v
```

A Central deve ser validada primeiro com PDFs fictícios ou anonimizados no Streamlit Cloud, antes do uso operacional.
