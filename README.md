# Organizador Medicina Web 2.0.2

Aplicação Streamlit para processar lotes de documentos de Medicina Ocupacional, baseada no motor documental do Organizador Medicina desktop v1.27.

## O que esta versão implementa

- Importação de planilha XLSX do Benner, com identificação por CPF e aliases.
- Upload de PDFs individuais ou de um ZIP contendo PDFs.
- Validação estrutural de PDFs, contagem de páginas e identificação de arquivos protegidos/corrompidos.
- OCR local no servidor usando RapidOCR + ONNX Runtime e leitura de texto nativo com PyMuPDF.
- Classificação de ASO, prontuário, termo de alteração e exames reconhecidos pelo motor v1.27.
- Reconhecimento de Ficha Clínica, laudos UPSEG/Mais Laudo e candidatos a radiografias visuais pelas regras já presentes na v1.27.
- Agrupamento UPSEG com validação de identidade, data, tipo de atendimento e exames indicados no ASO.
- Conferência manual de laudos com diferença exata de 1 dia em relação ao ASO, quando nome completo, atendimento, exame solicitado e CPF ou data de nascimento corroborada coincidem. A associação nunca é liberada automaticamente: exige marcação explícita na tela de revisão.
- Checklist de exames do ASO.
- Conferência de candidatos a ASO que estejam dentro de um prontuário e extração opcional de cópias independentes.
- Complementação de pendências com ASOs novos, utilizando um ZIP de continuidade com PDFs pendentes e índice compacto.
- Movimentação somente após confirmação explícita na interface.
- Geração de ZIPs de dossiês e de um pacote separado para continuidade de pendências.
- Relatório CSV da movimentação.

## Limitações operacionais importantes

1. Esta aplicação não acessa diretamente a unidade de rede `X:` do computador do usuário. O resultado é entregue em ZIPs para extração/arquivamento na rede autorizada.
2. O Community Cloud tem recursos limitados e pode reiniciar a aplicação. O armazenamento temporário da sessão não é armazenamento permanente. Baixe todas as partes de dossiês e o ZIP `CONTINUIDADE_PENDENCIAS` antes de encerrar a sessão.
3. O protótipo serializa processamentos entre usuários para evitar conflitos no mecanismo v1.27, que utiliza caminhos globais e SQLite. Não é processamento paralelo multiusuário.
4. Os uploads têm limite operacional total de 300 MB por execução, limite inicial de 4.000 PDFs e 15.000 páginas. Esses são guardrails do protótipo, não garantia de que o Community Cloud processará um lote desse tamanho. Comece com PDFs de teste e aumente o volume gradualmente.
5. Os ZIPs de saída são divididos em partes de aproximadamente 80 MB. Para arquivar os dossiês, crie/abra a pasta oficial `DOSSIE COLABORADORES` e extraia todas as partes `DOSSIES_PRONTOS` diretamente dentro dela. Os nomes das pastas dos colaboradores ficam na raiz de cada ZIP, sem criar uma pasta intermediária adicional. Um único PDF excepcionalmente grande pode ultrapassar o alvo de divisão.
6. O pacote de continuidade contém documentos pendentes e metadados mínimos de identificação. Trate-o como material confidencial.
7. A versão Web ainda precisa ser validada com documentos de teste representativos no próprio Community Cloud. O OCR real não foi executado no ambiente de desenvolvimento desta entrega.

## Segurança e privacidade

- Crie o aplicativo como **Private** no Streamlit Community Cloud e restrinja os convidados aos usuários autorizados.
- Não torne este repositório público.
- Nunca adicione PDFs, planilhas Benner, bancos SQLite, relatórios reais ou arquivos de continuidade ao GitHub.
- O Community Cloud hospeda os aplicativos nos Estados Unidos; essa localização não pode ser escolhida pelo usuário. Confirme que a aprovação interna para dados médicos cobre expressamente essa transferência internacional, os termos do provedor e as bases legais/garantias exigidas pela LGPD. Consulte a área de privacidade/encarregado da empresa antes de usar dados reais.
- O código não contém autenticação própria. O controle de acesso depende da configuração de aplicativo privado do Streamlit Community Cloud e da lista de convidados.
- O app não envia PDFs para uma API externa de OCR; o OCR é executado no processo Python da aplicação hospedada. O `requirements.txt` inclui `opencv-python-headless`, recomendado pelo RapidOCR 3.10+ em ambientes de servidor sem interface gráfica.

## Publicar no GitHub e Streamlit Community Cloud

1. Extraia este ZIP no computador.
2. Crie um repositório **privado** no GitHub, por exemplo `organizador-medicina-web`.
3. Envie o conteúdo desta pasta para a raiz do repositório. Não envie o `(APP).zip` original, banco SQLite, planilha Benner, PDFs ou relatórios.
4. Acesse `https://share.streamlit.io/` e entre com GitHub.
5. Crie um app a partir do repositório privado, selecione a branch `main` e o arquivo `app.py`.
6. Nas configurações do app, mantenha a visibilidade **Private** e convide apenas as pessoas autorizadas.
7. Nas configurações avançadas do deploy, selecione Python 3.12 e aguarde a instalação das dependências.
8. Primeiro use PDFs fictícios ou anonimizados. Confirme que a aplicação inicia e que o mecanismo RapidOCR é carregado antes de testar lotes maiores.

## Usar a aplicação

### Novo lote

1. Envie a planilha `.xlsx` exportada do Benner.
2. Envie PDFs individuais ou um ZIP com PDFs.
3. Clique em **ANALISAR DOCUMENTOS**.
4. Confira a classificação, o colaborador, o CPF mascarado, datas, checklist e pendências.
5. Se um prontuário contiver páginas candidatas a ASO, selecione as páginas que devem gerar cópia independente.
6. Clique em **CONFIRMAR E GERAR DOSSIÊS ZIP**.
7. Baixe todas as partes `DOSSIES_PRONTOS` e o pacote `CONTINUIDADE_PENDENCIAS`.

### Complementar pendências com ASOs

1. Envie a planilha Benner atualizada.
2. Envie todas as partes do ZIP `CONTINUIDADE_PENDENCIAS` da execução anterior.
3. Envie os novos ASOs (PDFs individuais ou ZIP contendo somente ASOs).
4. Clique em **COMPLEMENTAR PENDÊNCIAS COM ASOs**.
5. Confira as associações e confirme para gerar novos dossiês.
6. Baixe os novos dossiês e o novo pacote de continuidade.

## Testes locais (opcional)

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install pytest openpyxl
python -m pytest -q
streamlit run app.py
```

Os testes automatizados usam PDFs sintéticos e um OCR simulado para validar as regras de associação e movimentação sem depender de dados reais. A conferência de diferença de 1 dia também exige aprovação explícita do usuário. Faça um teste visual do RapidOCR real no Community Cloud.
