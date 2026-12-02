# Organizador Medicina Web 2.3.8 — OCR rápido experimental

## Perfil rápido reversível

- Adicionada a opção **OCR rápido (experimental)** na barra lateral; vem ativada por padrão para o teste.
- O perfil usa PP-OCRv6 Tiny para detecção e reconhecimento, mantém o classificador de orientação ligado e configura o ONNX Runtime com 2 threads intra-op e 1 inter-op.
- A renderização inicial passa de escala 2.0 para 1.35; a tentativa de refinamento passa de 2.5 para 1.85.
- Em documentos de clínica/UPSEG, o OCR complementar é dispensado somente quando a página já contém pelo menos 320 caracteres nativos e não há imagem incorporada ocupando 15% ou mais da página.
- Páginas com pouco texto ou imagem grande continuam indo ao OCR. Se o modelo Tiny não puder ser carregado/baixado, o app tenta voltar automaticamente ao PP-OCRv6 Small.
- Checkpoints são separados por perfil para nunca misturar resultados do modo rápido com os do modo anterior.
- Desmarcar a opção restaura o perfil balanceado anterior sem precisar reverter o código.

## Importante

O perfil rápido pode perder detalhes em letras pequenas, manuscritas, páginas inclinadas ou imagens de baixa qualidade. Antes de usar qualquer resultado, confira nome, CPF, data do documento e atendimento na Central de Conferência. A janela automática de associação de exames continua em 3 dias; nenhuma regra de associação foi modificada.

## Como testar

1. Aguarde o Streamlit sincronizar o commit e confirme a versão 2.3.8.
2. Deixe **OCR rápido (experimental)** marcado.
3. Use um lote pequeno de teste com cópias fictícias/desidentificadas que inclua PDFs digitais, PDFs escaneados, ASOs, laudos UPSEG e documentos com letras pequenas.
4. Anote o tempo total, o tempo por página, quantos itens ficaram em conferência e se nome/CPF/data/tipo foram lidos corretamente.
5. Compare com outro lote idêntico no perfil balanceado (desmarcando a opção). Para comparação justa, considere o aquecimento inicial do modelo e use os mesmos arquivos.
6. Se a precisão cair, desmarque a opção para voltar ao perfil anterior. O perfil anterior e seus checkpoints permanecem separados.

Não envie PDFs clínicos, planilhas Benner, relatórios ou checkpoints para o GitHub.
