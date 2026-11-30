# Organizador Medicina Web 2.0.2

- Corrigida a corroboração da data de nascimento em prontuários longos: quando o CPF explícito do documento de apoio coincide com o CPF do ASO, não é necessário que o tipo de atendimento também seja legível nesse documento de apoio.
- Laudos com diferença exata de um dia continuam sendo apenas candidatos à conferência manual; nunca são associados automaticamente.
- A tela passa a exibir a versão do motor e a base de identidade usada na candidata.
- O relatório preliminar registra as colunas `Divergências de data para conferência` e `Status da associação por data`.
