# Organizador Medicina Web 2.1.3

A versão 2.1.0 adiciona a Central de Conferência Manual à interface Streamlit.

## Como usar

1. Envie a planilha Benner e os PDFs/ZIP normalmente.
2. Clique em **ANALISAR DOCUMENTOS**.
3. Na revisão, abra **Central de Conferência Manual**.
4. Para PDF isolado: visualize as páginas, selecione o prontuário de destino, classifique o documento, informe quem conferiu e marque a confirmação.
5. Para corrigir classificação dentro de pacote: escolha o prontuário, escolha o PDF, selecione a classificação correta e, se aplicável, o alerta do checklist que está sendo resolvido.
6. Clique em **CONFIRMAR E GERAR DOSSIÊS ZIP** somente depois de revisar tudo.

A associação manual não acontece automaticamente. O sistema registra operador e horário, preserva o original até a confirmação geral e inclui o PDF selecionado no prontuário consolidado.

## Arquivos alterados

- `app.py`: integração da central na revisão.
- `modules/engine.py`: versão 2.1.0 e prevenção de movimentação duplicada dos PDFs anexados.
- `modules/manual_review.py`: visualização, associação e classificação manual.

## Regras de segurança

- Só são oferecidos como destino pacotes com colaborador, ASO, data e atendimento identificados.
- Pacotes com divergência de data ainda não aprovada não podem receber anexos.
- Duplicatas exatas são bloqueadas por SHA-256.
- Documentos permanecem nas pastas de origem até a confirmação geral.
- A central não altera PDFs já arquivados em execuções anteriores.

## Atenção

A Central de Conferência Manual deve ser validada com PDFs fictícios/anonimizados no Streamlit antes de uso operacional com prontuários reais. O Community Cloud usa armazenamento temporário; baixe os ZIPs finais e os pacotes de continuidade ao concluir a sessão.


## Atualização 2.1.1 — Validação conservadora do ASO

A cópia independente do ASO agora verifica páginas visualmente vazias antes de aplicar a validação de página única.

- Remove páginas visualmente vazias somente da cópia independente do ASO.
- Preserva todas as páginas com texto ou conteúdo visual.
- Mantém o PDF original de origem intacto até a publicação final do pacote.
- Se restarem zero ou mais de uma página com conteúdo, interrompe a movimentação e solicita conferência manual.
- Registra no relatório a quantidade de páginas originais, páginas mantidas e páginas em branco removidas.
- Não altera OCR, classificação, agrupamento UPSEG, checklist de exames, associação de documentos ou tratamento de outros PDFs.

Validação de referência: o ASO do lote de teste do Alisson tinha 2 páginas; a primeira continha o formulário ASO e a segunda estava visualmente vazia. A cópia final esperada mantém somente a página 1, sem modificar o original.


## Atualização 2.1.2 — Política de checklist com movimentação e ressalva

A partir da versão 2.1.2, exames ausentes ou correspondências inconclusivas no checklist do ASO não bloqueiam a movimentação de um pacote que já tenha passado pelas verificações de identidade, atendimento, associação e integridade dos documentos.

Comportamento:
- Checklist completo: o relatório identifica o dossiê como movimentado com checklist completo.
- Exames ausentes: o pacote é movimentado e marcado como **MOVIMENTADO COM RESSALVAS — EXAMES NÃO LOCALIZADOS**.
- Correspondências inconclusivas: o pacote é movimentado e marcado como **MOVIMENTADO COM RESSALVAS — CHECKLIST INCONCLUSIVO**.
- Sem lista de exames no ASO: o relatório identifica o checklist como não disponível/não avaliado.
- A interface exibe avisos na revisão e, após a movimentação, mostra quantos dossiês foram movimentados com ressalvas e quais exames precisam de atenção.
- O CSV final mantém campos separados para exames ausentes, correspondências inconclusivas, política aplicada e situação final do dossiê.

Importante: esta política **não libera** pacotes com identidade não confirmada, ASO/atendimento não associado, conflito de CPF, divergência de data pendente de aprovação ou falha estrutural de PDF. Ela altera apenas o tratamento dos alertas do checklist depois que os demais critérios de segurança foram satisfeitos.


## Atualização 2.1.3 — Conferência de pacotes UPSEG bloqueados

- A Central de Conferência agora identifica e lista pacotes UPSEG bloqueados exclusivamente pela quantidade mínima de laudos distintos.
- A pessoa pode visualizar o ASO e os PDFs originais do pacote na própria tela, antes da confirmação geral.
- A tela informa quantos laudos distintos foram encontrados e que o mínimo atual é dois.
- A visualização não libera o pacote automaticamente: não reduzimos a regra estrutural de segurança.
- Alertas de checklist são apresentados separadamente de bloqueios estruturais. Somente pacotes efetivamente prontos aparecem como movimentáveis com ressalvas.
- A política de checklist permite movimentar pacotes com exames faltantes/inconclusivos quando identidade, atendimento, data e associação estão seguros; o relatório marca o dossiê como **MOVIMENTADO COM RESSALVAS** e lista os exames não localizados.


## Atualização 2.2.0 — Central de Conferência simplificada

- A Central agora é o único local para resolver documentos não associados.
- Cada PDF isolado pode ser visualizado e anexado a um prontuário confirmado ou excluído do lote.
- Pacotes UPSEG bloqueados apenas pela quantidade mínima de laudos podem ser conferidos e liberados manualmente; bloqueios de identidade ou data continuam protegidos.
- Removida a seção para reclassificar PDFs que já estavam dentro de pacotes.
- Removido o campo de nome de quem conferiu.
- O botão final fica bloqueado enquanto houver item sem decisão na Central.
- A confirmação final encerra a Central daquele lote; ela não tenta mais abrir os caminhos temporários após a movimentação.
- A aplicação gera somente ZIP dos dossiês e relatório, sem ZIP separado de continuidade/pendências.
- Excluir um documento remove apenas a cópia temporária enviada nesta sessão; o original no computador do usuário não é apagado.
