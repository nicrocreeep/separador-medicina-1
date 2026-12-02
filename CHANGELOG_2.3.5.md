# Organizador Medicina Web 2.3.5

## Retomada de OCR após perda da sessão

- Salva o texto extraído de cada PDF concluído em checkpoint local, indexado pelo SHA-256 do arquivo.
- Mantém checkpoints separados para a leitura inicial e para o OCR complementar de documentos com sinais de ASO/UPSEG/clínica.
- Ao executar novamente o mesmo conjunto de uploads, recupera os arquivos preparados e reaproveita os checkpoints existentes.
- Arquivos alterados ou diferentes não reutilizam checkpoints antigos.
- Se a gravação do checkpoint falhar, o OCR continua normalmente; a análise não é bloqueada por falha de cache.

## Regras preservadas

- Não altera a classificação de documentos.
- Não altera os critérios de identificação de colaborador.
- Não altera a associação de exames nem a janela automática de 3 dias.
- Não altera a Central de Conferência ou a movimentação final.

## Limite importante

Os checkpoints ficam no armazenamento temporário da instância Streamlit. Podem sobreviver a uma perda de sessão/reexecução enquanto a mesma instância e seu disco temporário permanecerem disponíveis, mas não são armazenamento permanente e não garantem recuperação após substituição completa do container.
