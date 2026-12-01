# Organizador Medicina Web 2.2.0

## Central de Conferência simplificada

- Reunida em uma única central a visualização, associação e exclusão dos documentos que não foram associados automaticamente.
- Cada PDF isolado pode ser visualizado página por página e anexado manualmente a um prontuário com identidade/atendimento confirmados.
- Cada PDF isolado pode ser excluído do lote. A exclusão remove apenas a cópia temporária enviada ao aplicativo, na confirmação final; o arquivo original do computador não é apagado.
- Pacotes UPSEG bloqueados exclusivamente pela quantidade mínima de laudos podem ser conferidos e liberados manualmente, desde que a identidade, ASO, data e tipo de atendimento estejam confirmados e não existam outros bloqueios.
- O botão final impede a movimentação enquanto houver item sem decisão na Central.
- A Central não é mostrada após a movimentação final, evitando a tentativa de abrir caminhos temporários que já foram movidos.

## Simplificações solicitadas

- Removida a seção para alterar a nomenclatura/classificação de PDFs já incluídos em pacotes.
- Removido o campo “Nome de quem conferiu”.
- Removido o modo de complementação que exigia pacote de continuidade.
- Removida a geração de ZIP separado de continuidade/pendências.
- O sistema gera apenas o ZIP principal dos dossiês e o relatório CSV.

## Checklist

- Exames faltantes/inconclusivos não bloqueiam a movimentação quando a identidade e a associação do pacote estão seguras.
- O dossiê fica marcado como “MOVIMENTADO COM RESSALVAS”; o relatório lista os exames ausentes e as correspondências inconclusivas.
- A movimentação com ressalvas não declara o prontuário clinicamente completo.

## Segurança

- A execução final recusa qualquer análise com itens não prontos que não tenham sido anexados, confirmados manualmente ou excluídos.
- A exclusão só opera em arquivos da pasta temporária de Entrada/Pendências desta sessão.
- Falhas técnicas de movimentação permanecem registradas e os arquivos não movidos podem ser preservados no ZIP principal sob ARQUIVOS_NAO_MOVIMENTADOS.
