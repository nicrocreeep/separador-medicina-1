# Organizador Medicina Desktop — versão local inicial

Esta versão é uma interface Windows local para o motor documental existente. Ela não substitui o app Streamlit da branch main; o aplicativo local está na branch desktop-local.

## Funcionalidades desta primeira entrega

- Configuração da pasta oficial de dossiês.
- Importação da planilha Benner e PDFs/ZIPs.
- OCR e agrupamento UPSEG com checkpoints persistidos no disco local, por SHA-256 e por PDF concluído.
- Retomada de lote interrompido depois de fechar e reabrir o aplicativo.
- Persistência local da análise e das decisões da Central.
- Central de Pendências com pré-visualização das páginas do PDF.
- Associação manual de documento a pacote elegível, inclusive confirmação explícita de exceção de data superior a 3 dias.
- Exclusão de documento ou pacote somente do lote.
- Montagem manual de pacote a partir de ASO parcial, com seleção de funcionário no Benner, atendimento, data e laudos.
- Confirmação manual de pacote bloqueado somente pela quantidade de laudos.
- Aprovação manual dos casos de correspondência de data sinalizados.
- Seleção das páginas de ASO encontradas dentro de prontuários para gerar cópias independentes, preservando o prontuário completo.
- Complementação de pendências existentes com ASOs novos, reutilizando o índice local e checkpoints individuais.
- Movimentação final e relatório CSV.

## Instalação no Windows

1. Baixe o repositório na branch desktop-local ou use Code > Download ZIP nesta branch.
2. Extraia o ZIP numa pasta local, por exemplo C:\OrganizadorMedicinaDesktop.
3. Instale Python 3.12 de 64 bits e marque Add Python to PATH durante a instalação.
4. Dê dois cliques em INSTALAR_E_INICIAR.bat.
5. Na primeira execução, escolha a pasta oficial dos dossiês da Medicina.

O instalador cria um ambiente virtual .venv, instala as dependências do OCR e inicia desktop_app.py. Na primeira instalação, é necessária conexão à internet para baixar pacotes e pesos do RapidOCR. Depois, o processamento e os arquivos de trabalho ficam no computador.

## Persistência e retomada

Os lotes ficam em (APP)\LOTES\<id-do-lote>, dentro da estrutura configurada. Cada PDF concluído tem checkpoints no subdiretório OCR_CHECKPOINTS. O arquivo analise.json guarda o resultado e as decisões da Central. Para retomar, abra o aplicativo e selecione o lote em Retomar lote interrompido.

Não apague a pasta (APP) enquanto houver lotes em andamento. Faça backup dessa pasta e dos dossiês oficiais conforme a política da empresa.

## Privacidade

A aplicação local não envia PDFs ou planilha Benner para o GitHub. Não publique arquivos médicos, a base SQLite, lotes, relatórios ou checkpoints. Restrinja o acesso ao computador e às pastas de saída.

## Observação sobre validação

Esta é a primeira entrega desktop local. O motor e as regras existentes são reaproveitados; a nova interface precisa ser validada com cópias fictícias ou desidentificadas antes do uso operacional. O OCR continua dependendo da capacidade do computador, do número de páginas, da qualidade e da presença de texto digital. Localmente removemos a limitação de CPU do Streamlit, mas não há garantia de tempo fixo por PDF.
