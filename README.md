# Organizador Medicina Web 2.3.3

Aplicação Streamlit para leitura de documentos ocupacionais, importação da base Benner, agrupamento de pacotes UPSEG, conferência manual e geração de dossiês.

## Fluxo de uso

1. Envie a planilha Benner atualizada e os PDFs ou ZIP com PDFs.
2. Clique em **ANALISAR DOCUMENTOS**.
3. Confira o resumo, o relatório preliminar e os alertas de checklist.
4. Use a **Central de Conferência** para resolver documentos não associados:
   - Visualize o PDF original;
   - Junte um documento a um prontuário confirmado;
   - Monte manualmente um pacote a partir de um ASO parcialmente reconhecido, escolhendo o colaborador no Benner, o atendimento, a data e os laudos;
   - Confirme manualmente um pacote bloqueado somente pela quantidade mínima de laudos; ou
   - Exclua o item do lote.
5. Quando todos os itens tiverem sido associados, montados, confirmados ou excluídos, clique em **CONFIRMAR E GERAR DOSSIÊS ZIP**.
6. Baixe o ZIP dos dossiês e o relatório CSV.

## Atualização 2.3.5 — Retomada de OCR após perda da sessão

- Cada PDF concluído recebe um checkpoint local, separado entre leitura normal e OCR complementar.
- Os checkpoints são identificados pelo SHA-256 do conteúdo; arquivos diferentes nunca reutilizam o texto de outro PDF.
- Se a sessão Streamlit for perdida e o mesmo Benner e os mesmos uploads forem selecionados novamente, a aplicação recupera o lote preparado no diretório temporário e reutiliza os PDFs já lidos.
- A classificação, a identificação, os critérios de associação e a janela de 3 dias não foram alterados.
- Os checkpoints ficam no armazenamento temporário da instância Streamlit. Eles ajudam após uma perda de sessão enquanto o armazenamento local da instância ainda existir, mas não são um backup permanente e podem desaparecer quando a plataforma substituir a instância/container.

## Atualização 2.3.4 — Associação manual fora da janela de 3 dias

- A associação automática continua limitada à janela de até 3 dias antes/depois do ASO.
- Na Central de Conferência, um PDF com data a mais de 3 dias pode ser anexado manualmente a um prontuário confirmado, mediante confirmação explícita do usuário.
- A exceção fica destacada nas colunas **Status da associação por data** e **Documentos associados fora da janela de 3 dias** do relatório CSV.
- A montagem manual de pacote a partir de ASO também permite selecionar laudos fora da janela, mas exige confirmação separada e registra a exceção.
- A confirmação manual não altera a regra de associação automática nem libera documentos automaticamente.

## Atualização 2.3.3 — Reconhecimento de exames do checklist

- Adicionada a categoria **Urina (acetona)** no checklist do ASO e na leitura dos laudos.
- Ampliado o reconhecimento de radiografia da coluna lombossacra para tolerar erros comuns de OCR, como "RAO X" e "LOMBO-SACA".
- A categoria existente **Audiometria** permanece inalterada: quando não há laudo associado, continua aparecendo como exame não localizado.
- As opções continuam sendo comparadas com os documentos anexados ao mesmo prontuário; cadastrar o nome do exame não significa marcá-lo como encontrado sem evidência no PDF.

## Atualização 2.3.2 — Central de Conferência mais direta

- Removidos os quadradinhos de confirmação imediatamente antes de **JUNTAR AO PRONTUÁRIO** e **EXCLUIR DOCUMENTO DO LOTE**.
- Os dois botões executam a ação diretamente após o clique.
- Anexar continua validando prontuário de destino, identidade, janela de três dias e duplicidade.
- Excluir retira somente a cópia temporária enviada ao aplicativo; não apaga o arquivo original do computador.

## Atualização 2.3.1 — Associação por data e montagem manual

### Janela de 3 dias entre ASO e exame

- Um exame pode ser associado ao mesmo atendimento quando sua data estiver até 3 dias antes ou depois da data do ASO.
- A associação automática exige nome completo compatível, mesmo tipo de atendimento, exame solicitado no ASO (ou ficha clínica reconhecida) e confirmação forte de identidade por CPF ou data de nascimento corroborada.
- O prontuário e a pasta final usam a data do ASO como referência, portanto exames de dias diferentes dentro da janela não criam pastas separadas.
- Quando falta CPF/data de nascimento corroborada, mas nome, atendimento e exame são compatíveis, o documento vira candidato à conferência manual.
- Diferença superior a 3 dias não é associada automaticamente. A mesma regra vale para associação manual quando a data do exame está legível.
- Se houver mais de um ASO concorrente para a mesma pessoa, a associação ambígua continua para conferência.

### Deduplicação de ASOs

- ASOs byte-a-byte idênticos são consolidados em uma única âncora por SHA-256 antes da associação.
- A duplicata é registrada no relatório e tratada junto das fontes do pacote, em vez de competir como um segundo atendimento.
- O sistema não considera documentos diferentes como duplicados apenas por terem o mesmo nome.

### Montagem manual a partir de ASO parcialmente reconhecido

- A Central exibe ASOs isolados que foram reconhecidos parcialmente, mas não puderam ser usados automaticamente.
- O usuário visualiza o PDF, pesquisa e seleciona o funcionário no Benner, confirma o tipo de atendimento e a data, escolhe os laudos e confirma o conjunto.
- Os PDFs escolhidos entram no mesmo fluxo de consolidação do prontuário e separação do ASO.
- Documentos com data legível a mais de 3 dias do ASO são retirados da lista e não podem ser anexados àquele pacote.
- Quando a data não pode ser lida, o sistema não inventa uma data: a decisão depende da conferência visual e da confirmação explícita.
- Um documento escolhido manualmente não é movimentado uma segunda vez como arquivo individual.

### Central e checklist

- A Central continua sendo o único local para resolver itens não associados.
- Não solicita nome de quem conferiu.
- Não contém seção para reclassificar PDFs que já foram corretamente agrupados.
- Exames faltantes ou inconclusivos no checklist não bloqueiam a movimentação quando identidade e associação estão seguras; o dossiê recebe **MOVIMENTADO COM RESSALVAS**.
- Bloqueios de identidade, tipo de atendimento, data fora da janela ou estrutura do PDF continuam exigindo conferência.
- Não é gerado ZIP separado de pendências/continuidade.

## Segurança e dados

- A exclusão manual remove somente a cópia temporária enviada ao aplicativo; não apaga o arquivo original no computador do usuário.
- A confirmação final exige que todos os itens sem associação tenham uma decisão na Central.
- Falhas técnicas podem deixar arquivos preservados na área de não movimentados e registradas no relatório.
- O Community Cloud usa armazenamento temporário. Baixe os dossiês e o relatório antes de encerrar a sessão.
- Não coloque prontuários, planilhas Benner, bancos operacionais ou relatórios reais no repositório GitHub.

## Testes

Execute localmente:

```bash
python -m compileall -q app.py modules tests
python -m unittest discover -s tests -v
```

A versão deve ser validada primeiro com PDFs fictícios ou anonimizados no Streamlit Cloud antes de uso operacional.
