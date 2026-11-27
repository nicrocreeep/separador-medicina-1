# Validação e limites — Organizador Medicina Web 2.0

## Origem do motor

O módulo `modules/engine.py` foi extraído/adaptado do motor da versão desktop 1.27. Das 94 funções de topo encontradas no código desktop, 91 funções de processamento foram transportadas sem omissões adicionais; as rotinas Tkinter `ensure_configuration`, `open_folder` e `main` foram substituídas pela configuração de workspace e interface Streamlit. O projeto mantém as regras de OCR, classificação, identidade, agrupamento UPSEG, checklist e movimentação do motor de origem.

## Testes executados nesta entrega

- Compilação Python (`compileall`) do app, módulos e testes: aprovada.
- 6 testes automatizados com PDFs sintéticos e OCR simulado: aprovados.
- Importação estrutural do `app.py` com Streamlit simulado: aprovada.
- Teste sintético de importação Benner, identificação de colaborador e movimentação de ASO: aprovado.
- Teste sintético de agrupamento UPSEG com prontuário consolidado e ASO separado: aprovado.
- Teste de exportação e restauração do ZIP de continuidade, com índice de pendências: aprovado.
- Teste de estrutura dos ZIPs para extração diretamente na raiz da pasta de dossiês: aprovado.
- Regras de segurança de ZIP para caminhos inseguros, links simbólicos e arquivos com compressão suspeita: implementadas.

## O que ainda não foi testado

- A instalação real das dependências no Streamlit Community Cloud.
- A inicialização real do RapidOCR/ONNX Runtime no Community Cloud.
- O OCR de documentos reais no servidor hospedado.
- O desempenho com 2.000 PDFs ou lotes de milhares de páginas.
- A retomada depois de reinício do Community Cloud em condições reais.
- A comparação de precisão, documento a documento, contra a versão desktop 1.27.

## Limitações operacionais do protótipo

- O Community Cloud possui recursos compartilhados e limitados. Não existe garantia de tempo de processamento ou de que um lote grande termine antes de uma interrupção/reinicialização.
- O processamento foi serializado no processo da aplicação para impedir que duas sessões alterem simultaneamente os caminhos globais usados pelo motor desktop adaptado.
- Os arquivos de trabalho ficam no armazenamento temporário da sessão. Baixe todas as partes dos dossiês e o ZIP de continuidade antes de limpar/encerrar a sessão.
- O ZIP de continuidade é necessário para transportar as pendências e o índice compacto entre sessões. Sem ele, não há garantia de que o histórico pendente sobreviva a uma reinicialização.
- O pacote de dossiês precisa ser extraído na pasta oficial `DOSSIE COLABORADORES`; as pastas dos colaboradores aparecem diretamente na raiz do ZIP.
- O aplicativo não acessa diretamente a unidade de rede do computador e não substitui o processo interno de arquivamento na rede.
- A complementação de ASOs segue a lógica de complementação já existente na versão desktop 1.27. Recuperar automaticamente ASOs que tenham sido classificados incorretamente como pendência exige uma evolução separada.

## Dados médicos e privacidade

Não publique documentos, planilhas Benner, bancos de dados, relatórios ou ZIPs operacionais no GitHub. O Streamlit Community Cloud hospeda aplicações nos Estados Unidos; valide que a aprovação da empresa cobre especificamente a transferência internacional e os requisitos aplicáveis da LGPD antes de inserir dados reais. Comece com documentos fictícios ou anonimizados.
