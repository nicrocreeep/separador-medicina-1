# Organizador Medicina Web 2.3.3

## Reconhecimento de exames ocupacionais

- Mapeia a nomenclatura **Urina (acetona)** como categoria própria do checklist.
- Reconhece variações do OCR para radiografia da coluna lombossacra, incluindo "RAO X coluna lombo-saca", além das grafias corretas "RAIO X" e "RX".
- Aplica os aliases tanto à extração dos exames marcados no ASO quanto ao reconhecimento do conteúdo dos laudos.
- Mantém o comportamento da audiometria: se o ASO solicita audiometria e nenhum laudo de audiometria está associado, o checklist continua indicando exame não localizado.

## Testes de regressão

- Variações "RAO X coluna lombo-saca", "RAIO X da coluna lombo-sacra" e "RX digital da coluna lombossacra".
- Nomenclatura "URINA(ACETONA)" no ASO e no conteúdo do laudo.
- Conferência com os dois exames presentes e audiometria ausente: o único item faltante deve continuar sendo Audiometria.
