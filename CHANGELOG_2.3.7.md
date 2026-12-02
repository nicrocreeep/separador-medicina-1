# Organizador Medicina Web 2.3.7

## Recuperação de PDFs ausentes na Central de Conferência

- Quando um item pendente permanece na análise, mas seu PDF não existe mais na pasta temporária, a Central agora oferece um campo para reenviar aquele arquivo individual.
- O sistema exige o nome original e valida o conteúdo por SHA-256 contra a impressão digital registrada durante a análise.
- Um arquivo com nome ou conteúdo diferente é recusado; a referência anterior não é substituída.
- Após validação, o PDF é salvo em ENTRADAS DOCUMENTOS/_RECUPERADOS e as referências do item são atualizadas.
- O item retorna automaticamente à lista normal da Central, com visualização, download, associação manual a um prontuário elegível ou exclusão do lote.
- A regra automática de 3 dias continua ativa. Exceções de data seguem exigindo confirmação manual.
- Pacotes com vários PDFs ou itens sem hash individual não aceitam recuperação parcial por segurança.

## Limitação importante

Os arquivos de processamento continuam em armazenamento temporário do servidor Streamlit. A recuperação permite reconstruir um PDF ausente quando o usuário possui o original; ela não transforma o armazenamento temporário em armazenamento permanente. Faça a conferência e gere/baixe os ZIPs antes de reiniciar ou limpar a sessão.

## Privacidade

Não enviar PDFs clínicos, planilhas Benner, relatórios ou checkpoints para o GitHub. A recuperação acontece no armazenamento temporário da execução do aplicativo.
