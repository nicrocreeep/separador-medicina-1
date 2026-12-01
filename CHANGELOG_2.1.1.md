# Organizador Medicina Web 2.1.1

## Correção: ASO com página em branco

- A validação da cópia independente do ASO agora renderiza cada página em escala de cinza e verifica se há conteúdo visual real.
- Páginas com texto são sempre preservadas.
- Páginas com conteúdo visual significativo são preservadas, mesmo que não tenham camada de texto.
- Somente páginas praticamente brancas (sem texto e com no máximo 8 pixels escuros ou 0,001% da área renderizada) são tratadas como páginas vazias.
- Páginas vazias são removidas apenas da cópia independente do ASO; o PDF original não é editado.
- Se, após a filtragem, restarem zero ou mais de uma página com conteúdo, a movimentação continua bloqueada e exige conferência manual.
- O relatório registra páginas originais, páginas válidas, páginas em branco removidas e números de páginas mantidas.

## Escopo preservado

A mudança ocorre exclusivamente na criação da cópia independente do ASO dentro do agrupamento UPSEG. Não altera:
- OCR ou resolução de leitura.
- Classificação de exames.
- Associação por nome, CPF, data ou atendimento.
- Agrupamento de laudos UPSEG.
- Checklist do ASO.
- Movimentação de documentos não-ASO.
- Geração do prontuário consolidado com todos os PDFs de origem.

## Teste de referência

No PDF de teste do Alisson Rodrigues:
- 2 páginas no arquivo original.
- Página 1: ASO preenchido.
- Página 2: visualmente vazia.
- Resultado esperado: cópia independente com 1 página; original permanece intacto até a confirmação do pacote.
