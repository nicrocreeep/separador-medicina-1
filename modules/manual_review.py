from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

ATTACHMENT_TYPES = {
    "Documento complementar (não altera o checklist)": None,
    "Acuidade visual": "ACUIDADE_VISUAL",
    "Audiometria": "AUDIOMETRIA",
    "Espirometria": "ESPIROMETRIA",
    "Hemograma completo": "HEMOGRAMA",
    "Exame clínico / ficha clínica": "EXAME_CLINICO",
    "Eletrocardiograma (ECG)": "ELETROCARDIOGRAMA",
    "Eletroencefalograma (EEG)": "ELETROENCEFALOGRAMA",
    "Raio X da coluna cervical": "RX_COLUNA_CERVICAL",
    "Raio X da coluna lombossacra": "RX_COLUNA_LOMBO_SACRA",
    "Raio X do quadril / bacia": "RX_QUADRIL",
    "Raio X do tórax PA-OIT": "RX_TORAX_OIT",
    "Radiografia — região não especificada": "RADIOGRAFIA",
    "Glicemia / glicose": "GLICEMIA",
    "Gama GT": "GAMA_GT",
    "TGO": "TGO",
    "TGP": "TGP",
    "Avaliação psicológica/psicossocial": "PSICOSSOCIAL",
    "Teste de Romberg / equilíbrio": "EQUILIBRIO_ROMBERG",
    "Cádmio": "CADMIO",
    "Chumbo": "CHUMBO",
    "Cromo": "CROMO",
    "Manganês": "MANGANES",
    "Tipagem sanguínea": "TIPAGEM_SANGUINEA",
}

CLASSIFICATION_TYPES = {k: v for k, v in ATTACHMENT_TYPES.items() if v}


def _safe_pdf_path(raw_path: str, engine) -> Path:
    path = Path(raw_path).resolve()
    allowed_roots = [Path(engine.ENTRY_DIR).resolve(), Path(engine.PENDING_DIR).resolve()]
    if not any(path == root or root in path.parents for root in allowed_roots):
        raise ValueError("O arquivo selecionado não pertence à Entrada nem à pasta de pendências desta sessão.")
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("O PDF selecionado não está disponível nesta sessão.")
    return path


def _pdf_page_count(path: Path, engine) -> int:
    if engine.fitz is None:
        raise RuntimeError("O visualizador de PDF não está disponível neste ambiente.")
    with engine.fitz.open(path) as doc:
        if doc.is_encrypted or len(doc) < 1:
            raise ValueError("O PDF está protegido ou não contém páginas.")
        return len(doc)


def _safe_package_target(item: dict, row: dict) -> bool:
    if not (
        item.get("is_upseg_group")
        and item.get("aso_source")
        and item.get("employee")
        and item.get("folder_name")
        and item.get("date")
        and item.get("attendance_type")
    ):
        return False
    if item.get("date_review_required") and not item.get("date_review_approved"):
        return False
    if item.get("ready"):
        return True
    # Permite completar manualmente apenas o bloqueio de quantidade de laudos.
    reason = str(row.get("Resultado", "")).upper()
    return (
        "QUANTIDADE SUFICIENTE DE LAUDOS" in reason
        and not item.get("date_review_required")
        and not item.get("date_review_base_errors")
    )


def _package_targets(analysis: dict) -> list[tuple[int, dict, dict]]:
    targets = []
    for index, item in enumerate(analysis.get("items", [])):
        row_index = item.get("row_index")
        if row_index is None or not (0 <= int(row_index) < len(analysis.get("results", []))):
            continue
        row = analysis["results"][int(row_index)]
        if _safe_package_target(item, row):
            targets.append((index, item, row))
    return targets


def _pending_documents(analysis: dict, engine) -> list[tuple[int, dict, Path]]:
    result = []
    for index, item in enumerate(analysis.get("items", [])):
        if item.get("manual_attached_to") is not None or item.get("ready"):
            continue
        if item.get("is_upseg_group") and item.get("aso_source"):
            continue
        raw_path = item.get("source")
        if not raw_path:
            source_files = item.get("source_files", [])
            raw_path = source_files[0] if len(source_files) == 1 else None
        if not raw_path:
            continue
        try:
            path = _safe_pdf_path(str(raw_path), engine)
            result.append((index, item, path))
        except Exception:
            continue
    return result


def _render_pdf_preview(st, engine, path: Path, widget_key: str) -> None:
    if engine.fitz is None:
        st.warning("Pré-visualização indisponível: PyMuPDF não foi carregado.")
        return
    try:
        with engine.fitz.open(path) as doc:
            if doc.is_encrypted or len(doc) == 0:
                st.warning("Este PDF está protegido ou vazio.")
                return
            page_numbers = list(range(1, len(doc) + 1))
            page_number = st.selectbox(
                f"Página para visualizar ({len(doc)} no total)",
                options=page_numbers,
                format_func=lambda value: f"Página {value} de {len(doc)}",
                key=f"manual_page_{widget_key}",
            )
            page = doc[page_number - 1]
            pix = page.get_pixmap(matrix=engine.fitz.Matrix(1.35, 1.35), alpha=False)
            st.image(pix.tobytes("png"), caption=f"{path.name} — página {page_number}", use_container_width=True)
    except Exception as exc:
        st.error(f"Não foi possível visualizar o PDF: {exc}")


def _update_analysis_counts(analysis: dict) -> None:
    items = analysis.get("items", [])
    active_items = [item for item in items if item.get("manual_attached_to") is None]
    analysis["ready"] = sum(1 for item in active_items if item.get("ready"))
    analysis["review"] = sum(1 for item in active_items if not item.get("ready"))
    upseg = [item for item in active_items if item.get("is_upseg_group")]
    ready_upseg = [item for item in upseg if item.get("ready")]
    analysis["upseg_group_count"] = len(ready_upseg)
    analysis["upseg_pending_count"] = len(upseg) - len(ready_upseg)
    analysis["upseg_pdf_count"] = sum(int(item.get("source_count", 0) or 0) for item in ready_upseg)


def _append_unique_csv_value(row: dict, column: str, value: str) -> None:
    current = [part.strip() for part in str(row.get(column, "") or "").split(";") if part.strip()]
    if value and value not in current:
        current.append(value)
    row[column] = "; ".join(current)


def attach_pending_pdf(
    analysis: dict,
    source_index: int,
    target_index: int,
    classification_label: str,
    operator: str,
    confirmed: bool,
    engine,
) -> None:
    if not confirmed:
        raise ValueError("Marque a confirmação de que conferiu o documento.")
    if not str(operator).strip():
        raise ValueError("Informe o nome de quem realizou a conferência.")
    items = analysis.get("items", [])
    results = analysis.get("results", [])
    source_item = items[source_index]
    target_item = items[target_index]
    source_row = results[int(source_item["row_index"])]
    target_row = results[int(target_item["row_index"])]

    if not _safe_package_target(target_item, target_row):
        raise ValueError("O pacote escolhido não tem identidade e atendimento suficientemente confirmados.")
    raw_path = source_item.get("source")
    if not raw_path:
        source_files = source_item.get("source_files", [])
        raw_path = source_files[0] if len(source_files) == 1 else None
    if not raw_path:
        raise ValueError("Não foi possível localizar o PDF original desta pendência.")
    source_path = _safe_pdf_path(str(raw_path), engine)
    target_sources = [Path(value).resolve() for value in target_item.get("source_files", [])]
    if source_path in target_sources:
        raise ValueError("Este PDF já faz parte do pacote selecionado.")
    source_hash = engine.file_sha256(source_path)
    for other_index, other in enumerate(items):
        if other_index == source_index:
            continue
        if other.get("manual_attached_to") is not None:
            continue
        for value in other.get("source_files", []):
            try:
                if Path(value).resolve() == source_path:
                    raise ValueError("Este PDF já está reservado por outro pacote.")
            except OSError:
                continue
    for value in target_item.get("source_files", []):
        if Path(value).exists() and engine.file_sha256(Path(value)) == source_hash:
            raise ValueError("Este PDF é uma duplicata exata de um arquivo que já está no pacote.")

    page_count = _pdf_page_count(source_path, engine)
    exam_sources = [str(Path(value).resolve()) for value in target_item.get("exam_sources", [])]
    if str(source_path) not in exam_sources:
        exam_sources.append(str(source_path))
    source_files = [str(Path(value).resolve()) for value in target_item.get("source_files", [])]
    if str(source_path) not in source_files:
        source_files.append(str(source_path))

    target_item["exam_sources"] = exam_sources
    target_item["source_files"] = source_files
    target_item["source_count"] = len(source_files)
    target_item["unique_pages"] = int(target_item.get("unique_pages", 0) or 0) + page_count
    target_item["manual_attachments"] = list(target_item.get("manual_attachments", []))
    exam_key = ATTACHMENT_TYPES.get(classification_label)
    attachment_record = {
        "filename": source_path.name,
        "path": str(source_path),
        "classification": classification_label,
        "exam_key": exam_key,
        "operator": str(operator).strip(),
        "confirmed_at": datetime.now().isoformat(timespec="seconds"),
        "pages": page_count,
    }
    target_item["manual_attachments"].append(attachment_record)
    digest = "|".join(engine.file_sha256(Path(value)) for value in source_files)
    target_item["sha256"] = hashlib.sha256(digest.encode("utf-8")).hexdigest()

    target_row["Arquivos originais do pacote"] = " | ".join(Path(value).name for value in source_files)
    target_row["PDFs originais consolidados"] = len(exam_sources)
    target_row["Páginas analisadas"] = int(target_row.get("Páginas analisadas", 0) or 0) + page_count
    _append_unique_csv_value(target_row, "Classificações manuais", f"{source_path.name}: {classification_label} — conferido por {str(operator).strip()}")
    _append_unique_csv_value(target_row, "Correspondências para conferência",
                             f"Documento incluído manualmente: {source_path.name} ({classification_label})")
    if exam_key:
        _append_unique_csv_value(target_row, "Tipos de exames detectados", exam_key)
        checklist = target_item.get("exam_checklist") or {}
        label = engine.CHECKLIST_EXAM_LABELS.get(exam_key, classification_label)
        if label in checklist.get("requested", []):
            checklist["found"] = list(dict.fromkeys(list(checklist.get("found", [])) + [label]))
            checklist["missing"] = [value for value in checklist.get("missing", []) if value != label]
            target_item["exam_checklist"] = checklist
            target_row["Exames localizados nos PDFs associados"] = "; ".join(checklist.get("found", []))
            target_row["Exames não localizados"] = "; ".join(checklist.get("missing", []))
            if not checklist.get("missing") and not checklist.get("uncertain"):
                checklist["state"] = "completo"
                checklist["summary"] = "Todos os exames marcados no ASO foram localizados, incluindo a conferência manual."
                target_row["Status da conferência de exames"] = checklist["summary"]

    # A associação manual pode liberar um pacote bloqueado exclusivamente por falta
    # de quantidade, mas nunca remove bloqueios de identidade/data/atendimento.
    if not target_item.get("ready") and len(exam_sources) >= 2:
        target_item["ready"] = True
    target_row["Resultado"] = (
        "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO — documento adicional associado manualmente"
        if target_item.get("ready")
        else "CONFERIR — documento incluído manualmente, mas o pacote ainda possui outros bloqueios"
    )
    target_row["Destino final"] = (
        f"PRONTUARIO + ASO — {target_item.get('employee', '')} / "
        f"{target_item.get('attendance_type', '')} / {target_item.get('date', '')}"
    )

    source_item["manual_attached_to"] = int(target_index)
    source_item["manual_attachment_note"] = attachment_record
    source_row["Colaborador"] = target_item.get("employee", "")
    source_row["Tipo de atendimento"] = target_item.get("attendance_type", "")
    source_row["Resultado"] = (
        f"ANEXADO MANUALMENTE AO PACOTE DE {target_item.get('employee', '')} — "
        f"conferido por {str(operator).strip()}"
    )
    source_row["Destino final"] = (
        f"Incluído no prontuário de {target_item.get('employee', '')} — "
        f"{target_item.get('attendance_type', '')} — {target_item.get('date', '')}"
    )
    _update_analysis_counts(analysis)


def classify_package_pdf(
    analysis: dict,
    target_index: int,
    source_path_value: str,
    classification_label: str,
    unmapped_label: str,
    operator: str,
    confirmed: bool,
    engine,
) -> None:
    if not confirmed:
        raise ValueError("Marque a confirmação de que visualizou o PDF e conferiu a classificação.")
    if not str(operator).strip():
        raise ValueError("Informe o nome de quem realizou a conferência.")
    target_item = analysis["items"][target_index]
    target_row = analysis["results"][int(target_item["row_index"])]
    if not _safe_package_target(target_item, target_row):
        raise ValueError("O pacote não está liberado para conferência manual.")
    source_path = _safe_pdf_path(source_path_value, engine)
    package_exam_paths = {str(Path(value).resolve()) for value in target_item.get("exam_sources", [])}
    if str(source_path) not in package_exam_paths:
        raise ValueError("O PDF selecionado não pertence aos laudos deste pacote.")
    exam_key = CLASSIFICATION_TYPES.get(classification_label)
    if not exam_key:
        raise ValueError("Selecione uma categoria de exame válida.")
    page_count = _pdf_page_count(source_path, engine)
    label = engine.CHECKLIST_EXAM_LABELS.get(exam_key, classification_label)

    checklist = target_item.get("exam_checklist") or {}
    if unmapped_label and unmapped_label != "Somente registrar a classificação":
        uncertain = list(checklist.get("uncertain", []))
        if unmapped_label not in uncertain:
            raise ValueError("O alerta selecionado não está mais pendente neste pacote.")
        uncertain.remove(unmapped_label)
        checklist["uncertain"] = uncertain
        requested = list(checklist.get("requested", []))
        if label not in requested:
            requested.append(label)
        checklist["requested"] = requested
        found = list(checklist.get("found", []))
        if label not in found:
            found.append(label)
        checklist["found"] = found
        checklist["missing"] = [value for value in checklist.get("missing", []) if value != label]
        if checklist.get("missing"):
            checklist["state"] = "faltando"
            checklist["summary"] = "Ainda existem exames marcados no ASO não localizados."
        elif checklist.get("uncertain"):
            checklist["state"] = "inconclusivo"
            checklist["summary"] = "Ainda existem correspondências que precisam de conferência."
        else:
            checklist["state"] = "completo"
            checklist["summary"] = "Todos os exames marcados no ASO foram localizados ou confirmados manualmente."
        target_item["exam_checklist"] = checklist
        target_row["Exames marcados no ASO"] = "; ".join(checklist.get("requested", []))
        target_row["Exames localizados nos PDFs associados"] = "; ".join(checklist.get("found", []))
        target_row["Exames não localizados"] = "; ".join(checklist.get("missing", []))
        target_row["Correspondências para conferência"] = "; ".join(checklist.get("uncertain", []))
        target_row["Status da conferência de exames"] = checklist.get("summary", "")
    _append_unique_csv_value(target_row, "Tipos de exames detectados", exam_key)
    target_item["manual_classifications"] = list(target_item.get("manual_classifications", []))
    target_item["manual_classifications"].append({
        "filename": source_path.name,
        "path": str(source_path),
        "exam_key": exam_key,
        "exam_label": label,
        "resolved_unmapped_label": unmapped_label,
        "operator": str(operator).strip(),
        "confirmed_at": datetime.now().isoformat(timespec="seconds"),
        "pages": page_count,
    })
    _append_unique_csv_value(
        target_row,
        "Classificações manuais",
        f"{source_path.name}: {label} — conferido por {str(operator).strip()}",
    )
    if target_item.get("ready") and target_item.get("exam_checklist", {}).get("state") == "completo":
        target_row["Resultado"] = "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO — classificação manual conferida"
    _update_analysis_counts(analysis)




def _quantity_blocked_upseg_packages(analysis: dict) -> list[tuple[int, dict, dict]]:
    """Lista pacotes UPSEG bloqueados pela quantidade mínima de laudos distintos."""
    blocked = []
    results = analysis.get("results", [])
    for index, item in enumerate(analysis.get("items", [])):
        if not item.get("is_upseg_group") or not item.get("aso_source") or item.get("ready"):
            continue
        row_index = item.get("row_index")
        if row_index is None or not (0 <= int(row_index) < len(results)):
            continue
        row = results[int(row_index)]
        reason = str(row.get("Resultado", "")).casefold()
        if "quantidade suficiente de laudos distintos" in reason:
            blocked.append((index, item, row))
    return blocked


def render_manual_review(st, analysis: dict, engine, run_id: str) -> None:
    pending = _pending_documents(analysis, engine)
    targets = _package_targets(analysis)
    packages_with_sources = [
        (index, item, row) for index, item, row in targets
        if item.get("exam_sources")
    ]
    quantity_blocked = _quantity_blocked_upseg_packages(analysis)

    st.divider()
    st.subheader("Central de Conferência Manual")
    st.caption(
        "Visualize o PDF original, confirme o funcionário e o atendimento e associe o documento ao prontuário. "
        "Nada é incorporado ou removido antes do botão geral de confirmação."
    )

    if pending:
        st.markdown("#### 1. Anexar documento que ficou fora de um pacote")
        for source_index, source_item, source_path in pending:
            source_row = analysis.get("results", [])[int(source_item["row_index"])]
            title = f"{source_path.name} — {source_row.get('Tipo identificado') or 'tipo não identificado'}"
            with st.expander(title, expanded=False):
                left, right = st.columns([1.15, 1])
                with left:
                    _render_pdf_preview(st, engine, source_path, f"{run_id}_orphan_{source_index}")
                with right:
                    st.write("**Identificação extraída pelo sistema**")
                    st.write(f"Colaborador: {source_row.get('Colaborador') or 'não identificado'}")
                    st.write(f"CPF: {source_row.get('CPF mascarado') or 'não identificado'}")
                    st.write(f"Motivo: {source_row.get('Resultado') or 'não informado'}")
                    if not targets:
                        st.warning("Ainda não há um pacote com ASO e atendimento confirmados para receber este PDF.")
                        continue
                    target_indices = [entry[0] for entry in targets]
                    target_labels = {
                        entry[0]: (
                            f"{entry[1].get('employee')} — {entry[1].get('attendance_type')} — {entry[1].get('date')}"
                        ) for entry in targets
                    }
                    target_index = st.selectbox(
                        "Associar ao prontuário de",
                        options=target_indices,
                        format_func=lambda value: target_labels[value],
                        key=f"manual_target_{run_id}_{source_index}",
                    )
                    classification_label = st.selectbox(
                        "O que é este documento?",
                        options=list(ATTACHMENT_TYPES.keys()),
                        key=f"manual_type_{run_id}_{source_index}",
                    )
                    operator = st.text_input(
                        "Nome de quem conferiu",
                        key=f"manual_operator_{run_id}_{source_index}",
                    )
                    confirmed = st.checkbox(
                        "Visualizei o documento e confirmo que pertence a este funcionário e atendimento.",
                        key=f"manual_confirm_{run_id}_{source_index}",
                    )
                    if st.button(
                        "ANEXAR AO PRONTUÁRIO",
                        type="primary",
                        key=f"manual_attach_{run_id}_{source_index}",
                        use_container_width=True,
                    ):
                        try:
                            attach_pending_pdf(
                                analysis, source_index, int(target_index), classification_label,
                                operator, confirmed, engine,
                            )
                            st.success("Documento associado. Ele será incorporado ao prontuário quando você confirmar a geração dos ZIPs.")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))
    else:
        st.success("Não há PDFs isolados disponíveis para associação manual neste lote.")

    if quantity_blocked:
        st.markdown("#### 2. Revisar pacote UPSEG bloqueado por quantidade de laudos")
        st.info(
            "Estes pacotes foram identificados e preservados, mas não podem ser montados ainda: "
            "o sistema encontrou menos de dois laudos distintos. Este bloqueio é diferente do checklist de exames."
        )
        for package_index, package_item, package_row in quantity_blocked:
            exam_sources = list(package_item.get("exam_sources", []))
            source_files = list(package_item.get("source_files", []))
            with st.expander(
                f"{package_item.get('employee') or 'Colaborador'} — "
                f"{package_item.get('attendance_type') or 'Atendimento'} — "
                f"{package_item.get('date') or 'Data'}",
                expanded=False,
            ):
                st.warning(
                    f"Laudos distintos identificados: {len(exam_sources)}. "
                    "Mínimo exigido atualmente: 2. O pacote permanecerá em PENDENTES_CONFERENCIA."
                )
                st.caption(str(package_row.get("Resultado") or "Quantidade insuficiente de laudos distintos."))
                preview_paths = []
                for raw_path in source_files:
                    try:
                        preview_paths.append(_safe_pdf_path(str(raw_path), engine))
                    except Exception:
                        continue
                if preview_paths:
                    path_options = [str(path) for path in preview_paths]
                    selected_path = st.selectbox(
                        "Visualizar documento original deste pacote",
                        options=path_options,
                        format_func=lambda value: Path(value).name,
                        key=f"manual_blocked_source_{run_id}_{package_index}",
                    )
                    _render_pdf_preview(st, engine, Path(selected_path), f"{run_id}_blocked_{package_index}")
                else:
                    st.warning("Os PDFs originais deste pacote não estão disponíveis para pré-visualização nesta sessão.")
                st.caption(
                    "A visualização não libera o pacote automaticamente. Para montar o prontuário, "
                    "é necessário localizar outro laudo distinto. Se um único PDF contiver mais de um laudo, "
                    "a confirmação manual específica desse cenário ainda não está disponível nesta versão."
                )

    if packages_with_sources:
        st.markdown("#### 3. Corrigir a classificação de um PDF que já está dentro do pacote")
        package_indices = [entry[0] for entry in packages_with_sources]
        package_labels = {
            entry[0]: f"{entry[1].get('employee')} — {entry[1].get('attendance_type')} — {entry[1].get('date')}"
            for entry in packages_with_sources
        }
        selected_package = st.selectbox(
            "Selecione o prontuário para revisar",
            options=package_indices,
            format_func=lambda value: package_labels[value],
            key=f"manual_class_package_{run_id}",
        )
        target_item = analysis["items"][int(selected_package)]
        checklist = target_item.get("exam_checklist") or {}
        source_paths = [str(Path(value).resolve()) for value in target_item.get("exam_sources", [])]
        source_labels = {value: Path(value).name for value in source_paths}
        selected_source = st.selectbox(
            "Qual PDF dentro deste prontuário você conferiu?",
            options=source_paths,
            format_func=lambda value: source_labels[value],
            key=f"manual_class_source_{run_id}_{selected_package}",
        )
        left, right = st.columns([1.15, 1])
        with left:
            _render_pdf_preview(st, engine, Path(selected_source), f"{run_id}_inside_{selected_package}")
        with right:
            unmapped_options = [
                value for value in checklist.get("uncertain", [])
                if str(value).startswith("Exame marcado sem categoria reconhecida:")
            ]
            unmapped_choices = ["Somente registrar a classificação"] + unmapped_options
            selected_unmapped = st.selectbox(
                "Alerta do ASO que deseja resolver (opcional)",
                options=unmapped_choices,
                key=f"manual_unmapped_{run_id}_{selected_package}",
            )
            classification_label = st.selectbox(
                "Classificação confirmada após visualizar o PDF",
                options=list(CLASSIFICATION_TYPES.keys()),
                key=f"manual_class_type_{run_id}_{selected_package}",
            )
            operator = st.text_input(
                "Nome de quem conferiu",
                key=f"manual_class_operator_{run_id}_{selected_package}",
            )
            confirmed = st.checkbox(
                "Conferi visualmente este PDF e confirmo a classificação selecionada.",
                key=f"manual_class_confirm_{run_id}_{selected_package}",
            )
            if st.button(
                "SALVAR CLASSIFICAÇÃO MANUAL",
                type="primary",
                key=f"manual_class_save_{run_id}_{selected_package}",
                use_container_width=True,
            ):
                try:
                    classify_package_pdf(
                        analysis, int(selected_package), selected_source, classification_label,
                        selected_unmapped, operator, confirmed, engine,
                    )
                    st.success("Classificação manual registrada no pacote e no relatório.")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
