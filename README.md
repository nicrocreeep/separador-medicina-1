# Organizador Medicina Web 2.1.0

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
