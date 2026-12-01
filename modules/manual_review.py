from __future__ import annotations

from pathlib import Path


def _safe_pdf_path(raw_path: str, engine) -> Path:
    path = Path(raw_path).resolve()
    allowed_roots = [Path(engine.ENTRY_DIR).resolve(), Path(engine.PENDING_DIR).resolve()]
    if not any(path == root or root in path.parents for root in allowed_roots):
        raise ValueError("O arquivo não pertence à Entrada nem à pasta temporária de conferência desta execução.")
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise FileNotFoundError(
            "O PDF original não está mais disponível nesta execução. "
            "A Central de Conferência deve ser utilizada antes da confirmação final."
        )
    return path


def _pdf_page_count(path: Path, engine) -> int:
    if engine.fitz is None:
        raise RuntimeError("O visualizador de PDF não está disponível neste ambiente.")
    with engine.fitz.open(path) as doc:
        if doc.is_encrypted or len(doc) < 1:
            raise ValueError("O PDF está protegido ou não contém páginas.")
        return len(doc)


def _row_for_item(analysis: dict, item: dict) -> dict:
    row_index = item.get("row_index")
    results = analysis.get("results", [])
    if row_index is None or not (0 <= int(row_index) < len(results)):
        return {}
    return results[int(row_index)]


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
    reason = str(row.get("Resultado", "")).upper()
    return (
        "QUANTIDADE SUFICIENTE DE LAUDOS" in reason
        and not item.get("date_review_required")
        and not item.get("date_review_base_errors")
    )


def _package_targets(analysis: dict) -> list[tuple[int, dict, dict]]:
    targets = []
    for index, item in enumerate(analysis.get("items", [])):
        if item.get("manual_excluded") or item.get("manual_attached_to") is not None:
            continue
        row = _row_for_item(analysis, item)
        if _safe_package_target(item, row):
            targets.append((index, item, row))
    return targets


def _pending_documents(analysis: dict, engine) -> list[tuple[int, dict, Path]]:
    """Documentos individuais não associados. Pacotes com ASO são mostrados como pacote."""
    result = []
    seen_paths = set()
    for index, item in enumerate(analysis.get("items", [])):
        if item.get("ready") or item.get("manual_excluded") or item.get("manual_attached_to") is not None:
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
        except Exception:
            continue
        if str(path) in seen_paths:
            continue
        seen_paths.add(str(path))
        result.append((index, item, path))
    return result


def _blocked_packages(analysis: dict) -> list[tuple[int, dict, dict]]:
    result = []
    for index, item in enumerate(analysis.get("items", [])):
        if (
            not item.get("is_upseg_group")
            or not item.get("aso_source")
            or item.get("ready")
            or item.get("manual_excluded")
            or item.get("manual_attached_to") is not None
        ):
            continue
        row = _row_for_item(analysis, item)
        result.append((index, item, row))
    return result


def _render_pdf_preview(st, engine, path: Path, widget_key: str) -> None:
    if not path.exists():
        st.error(
            "Este arquivo não está mais disponível na pasta temporária. "
            "A conferência deve acontecer antes de confirmar a movimentação."
        )
        return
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
            st.image(
                pix.tobytes("png"),
                caption=f"{path.name} — página {page_number}",
                use_container_width=True,
            )
    except Exception as exc:
        st.error(f"Não foi possível visualizar o PDF: {exc}")


def _update_analysis_counts(analysis: dict) -> None:
    items = analysis.get("items", [])
    active_items = [
        item for item in items
        if item.get("manual_attached_to") is None and not item.get("manual_excluded")
    ]
    analysis["ready"] = sum(1 for item in active_items if item.get("ready"))
    analysis["review"] = sum(1 for item in active_items if not item.get("ready"))
    upseg = [item for item in active_items if item.get("is_upseg_group")]
    ready_upseg = [item for item in upseg if item.get("ready")]
    analysis["upseg_group_count"] = len(ready_upseg)
    analysis["upseg_pending_count"] = len(upseg) - len(ready_upseg)
    analysis["upseg_pdf_count"] = sum(int(item.get("source_count", 0) or 0) for item in ready_upseg)


def unresolved_count(analysis: dict) -> int:
    """Quantos itens ainda exigem decisão manual antes de gerar o ZIP final."""
    return sum(
        1 for item in analysis.get("items", [])
        if not item.get("ready")
        and item.get("manual_attached_to") is None
        and not item.get("manual_excluded")
    )


def attach_pending_pdf(
    analysis: dict,
    source_index: int,
    target_index: int,
    confirmed: bool,
    engine,
) -> None:
    if not confirmed:
        raise ValueError("Marque a confirmação de que o documento pertence ao atendimento selecionado.")

    items = analysis.get("items", [])
    results = analysis.get("results", [])
    source_item = items[source_index]
    target_item = items[target_index]
    source_row = _row_for_item(analysis, source_item)
    target_row = _row_for_item(analysis, target_item)

    if source_item.get("manual_excluded") or source_item.get("manual_attached_to") is not None:
        raise ValueError("Este documento já foi resolvido na Central.")
    if not _safe_package_target(target_item, target_row):
        raise ValueError("O prontuário escolhido não tem identidade e atendimento suficientemente confirmados.")

    raw_path = source_item.get("source")
    if not raw_path:
        source_files = source_item.get("source_files", [])
        raw_path = source_files[0] if len(source_files) == 1 else None
    if not raw_path:
        raise ValueError("Não foi possível localizar o PDF original desta pendência.")

    source_path = _safe_pdf_path(str(raw_path), engine)
    target_sources = [Path(value).resolve() for value in target_item.get("source_files", [])]
    if source_path in target_sources:
        raise ValueError("Este PDF já faz parte do prontuário selecionado.")

    source_hash = engine.file_sha256(source_path)
    for other_index, other in enumerate(items):
        if other_index == source_index:
            continue
        if other.get("manual_excluded") or other.get("manual_attached_to") is not None:
            continue
        for value in other.get("source_files", []):
            try:
                if Path(value).resolve() == source_path:
                    raise ValueError("Este PDF já está reservado por outro pacote.")
            except OSError:
                continue
        if other.get("source"):
            try:
                if Path(other["source"]).resolve() == source_path:
                    raise ValueError("Este PDF já está reservado por outro item.")
            except OSError:
                continue

    for value in target_item.get("source_files", []):
        target_path = Path(value)
        if target_path.exists() and engine.file_sha256(target_path) == source_hash:
            raise ValueError("Este PDF é uma duplicata exata de um arquivo que já está no prontuário.")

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
    digest = "|".join(engine.file_sha256(Path(value)) for value in source_files)
    import hashlib
    target_item["sha256"] = hashlib.sha256(digest.encode("utf-8")).hexdigest()

    target_row["Arquivos originais do pacote"] = " | ".join(Path(value).name for value in source_files)
    target_row["PDFs originais consolidados"] = len(exam_sources)
    target_row["Páginas analisadas"] = int(target_row.get("Páginas analisadas", 0) or 0) + page_count
    current_note = str(target_row.get("Correspondências para conferência", "") or "").strip()
    note = f"Documento anexado manualmente na Central: {source_path.name}"
    target_row["Correspondências para conferência"] = "; ".join(
        value for value in (current_note, note) if value
    )
    target_item["manual_attachments"] = list(target_item.get("manual_attachments", []))
    target_item["manual_attachments"].append({
        "filename": source_path.name,
        "path": str(source_path),
        "confirmed_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "pages": page_count,
    })

    # Se o único bloqueio era a quantidade mínima de dois PDFs de laudo,
    # o segundo PDF agora libera o pacote. O checklist continua mostrando
    # eventuais exames ainda não localizados.
    if not target_item.get("ready") and len(exam_sources) >= 2:
        target_item["ready"] = True
    target_row["Resultado"] = (
        "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO — documento anexado manualmente na Central"
        if target_item.get("ready")
        else "CONFERIR — documento anexado, mas o pacote ainda tem outro bloqueio"
    )
    target_row["Destino final"] = (
        f"PRONTUARIO + ASO — {target_item.get('employee', '')} / "
        f"{target_item.get('attendance_type', '')} / {target_item.get('date', '')}"
    )

    source_item["manual_attached_to"] = int(target_index)
    source_item["manual_attachment_note"] = {"filename": source_path.name}
    source_row["Resultado"] = (
        f"ANEXADO MANUALMENTE AO PRONTUÁRIO DE {target_item.get('employee', '')}"
    )
    source_row["Destino final"] = (
        f"Incluído no prontuário de {target_item.get('employee', '')} — "
        f"{target_item.get('attendance_type', '')} — {target_item.get('date', '')}"
    )
    _update_analysis_counts(analysis)


def exclude_document(analysis: dict, source_index: int, engine) -> None:
    """Exclui um PDF isolado somente do lote temporário; não apaga o original do computador."""
    items = analysis.get("items", [])
    source_item = items[source_index]
    if source_item.get("ready"):
        raise ValueError("Este documento já está associado a um pacote pronto; não pode ser excluído pela lista de pendências.")
    if source_item.get("manual_attached_to") is not None:
        raise ValueError("Este documento já foi anexado a outro prontuário.")
    raw_path = source_item.get("source")
    if not raw_path:
        source_files = source_item.get("source_files", [])
        raw_path = source_files[0] if len(source_files) == 1 else None
    if not raw_path:
        raise ValueError("Não foi possível localizar o PDF que deseja excluir.")
    path = _safe_pdf_path(str(raw_path), engine)
    source_item["manual_excluded"] = True
    source_item["manual_excluded_files"] = [str(path)]
    row = _row_for_item(analysis, source_item)
    row["Resultado"] = "EXCLUÍDO MANUALMENTE DO LOTE — não será incluído no ZIP final"
    row["Destino final"] = "Excluído na Central de Conferência"
    _update_analysis_counts(analysis)


def confirm_blocked_package(analysis: dict, package_index: int, confirmed: bool) -> None:
    """Permite liberar pacote com menos de dois laudos somente após revisão manual."""
    if not confirmed:
        raise ValueError("Confirme que visualizou os PDFs e que todos pertencem ao funcionário e atendimento indicados.")
    item = analysis["items"][package_index]
    row = _row_for_item(analysis, item)
    reason = str(row.get("Resultado", "")).upper()
    if not (
        item.get("is_upseg_group")
        and item.get("aso_source")
        and item.get("employee")
        and item.get("folder_name")
        and item.get("date")
        and item.get("attendance_type")
        and "QUANTIDADE SUFICIENTE DE LAUDOS" in reason
        and not item.get("date_review_required")
        and not item.get("date_review_base_errors")
        and len(item.get("exam_sources", [])) >= 1
    ):
        raise ValueError("Este pacote possui outros bloqueios além da quantidade de laudos e não pode ser liberado por esta confirmação.")
    item["ready"] = True
    item["manual_package_approved"] = True
    row["Resultado"] = "PRONTO PARA AGRUPAR — PACOTE CONFERIDO MANUALMENTE"
    row["Correspondências para conferência"] = (
        str(row.get("Correspondências para conferência", "") or "").strip()
        + ("; " if row.get("Correspondências para conferência") else "")
        + "Pacote e documentos confirmados manualmente na Central."
    )
    row["Destino final"] = (
        f"PRONTUARIO + ASO — {item.get('employee', '')} / "
        f"{item.get('attendance_type', '')} / {item.get('date', '')}"
    )
    _update_analysis_counts(analysis)


def exclude_package(analysis: dict, package_index: int) -> None:
    """Exclui do lote todo o pacote UPSEG bloqueado, sem afetar o original no computador."""
    item = analysis["items"][package_index]
    if item.get("ready"):
        raise ValueError("Este pacote já está pronto e não pode ser excluído pela Central de pendências.")
    source_files = [str(Path(value).resolve()) for value in item.get("source_files", [])]
    if not source_files:
        raise ValueError("O pacote não possui arquivos originais disponíveis.")
    item["manual_excluded"] = True
    item["manual_excluded_files"] = source_files
    row = _row_for_item(analysis, item)
    row["Resultado"] = "PACOTE EXCLUÍDO MANUALMENTE DO LOTE — não será incluído no ZIP final"
    row["Destino final"] = "Excluído na Central de Conferência"
    _update_analysis_counts(analysis)


def _quantity_blocked(item: dict, row: dict) -> bool:
    reason = str(row.get("Resultado", "")).upper()
    return (
        item.get("is_upseg_group")
        and item.get("aso_source")
        and not item.get("ready")
        and "QUANTIDADE SUFICIENTE DE LAUDOS" in reason
        and not item.get("date_review_required")
        and not item.get("date_review_base_errors")
        and bool(item.get("employee") and item.get("date") and item.get("attendance_type"))
        and len(item.get("exam_sources", [])) >= 1
    )


def render_manual_review(st, analysis: dict, engine, run_id: str) -> None:
    pending = _pending_documents(analysis, engine)
    targets = _package_targets(analysis)
    blocked = _blocked_packages(analysis)
    unresolved = unresolved_count(analysis)

    st.divider()
    st.subheader("Central de Conferência")
    st.caption(
        "Abra o documento, confira a identidade e escolha: anexar a um prontuário existente ou excluir do lote. "
        "Pacotes UPSEG bloqueados apenas pela quantidade de laudos também podem ser confirmados manualmente."
    )
    st.metric("Itens aguardando decisão", unresolved)

    if pending:
        st.markdown("#### Documentos sem associação")
        for source_index, source_item, source_path in pending:
            source_row = _row_for_item(analysis, source_item)
            title = f"{source_path.name} — {source_row.get('Colaborador') or 'colaborador não confirmado'}"
            with st.expander(title, expanded=False):
                left, right = st.columns([1.2, 1])
                with left:
                    _render_pdf_preview(st, engine, source_path, f"{run_id}_doc_{source_index}")
                with right:
                    st.write(f"**Identificação sugerida:** {source_row.get('Colaborador') or 'não identificada'}")
                    st.write(f"**Tipo reconhecido:** {source_row.get('Tipo identificado') or 'não identificado'}")
                    st.write(f"**Motivo:** {source_row.get('Resultado') or 'não informado'}")

                    if targets:
                        target_indices = [entry[0] for entry in targets]
                        target_labels = {
                            entry[0]: (
                                f"{entry[1].get('employee')} — {entry[1].get('attendance_type')} — {entry[1].get('date')}"
                            )
                            for entry in targets
                        }
                        target_index = st.selectbox(
                            "Juntar ao prontuário de",
                            options=target_indices,
                            format_func=lambda value: target_labels[value],
                            key=f"manual_target_{run_id}_{source_index}",
                        )
                        attach_confirmed = st.checkbox(
                            "Conferi o documento e confirmo que pertence a este atendimento.",
                            key=f"manual_confirm_attach_{run_id}_{source_index}",
                        )
                        if st.button(
                            "JUNTAR AO PRONTUÁRIO",
                            type="primary",
                            key=f"manual_attach_{run_id}_{source_index}",
                            use_container_width=True,
                        ):
                            try:
                                attach_pending_pdf(
                                    analysis, source_index, int(target_index), attach_confirmed, engine
                                )
                                st.success("Documento anexado. Ele será incorporado ao prontuário no ZIP final.")
                                st.rerun()
                            except Exception as exc:
                                st.error(str(exc))
                    else:
                        st.info("Ainda não existe um prontuário com identidade e atendimento confirmados para receber este documento.")

                    exclude_confirmed = st.checkbox(
                        "Confirmo que este documento está incorreto e deve ser retirado deste lote.",
                        key=f"manual_confirm_exclude_{run_id}_{source_index}",
                    )
                    if st.button(
                        "EXCLUIR DOCUMENTO DO LOTE",
                        key=f"manual_exclude_{run_id}_{source_index}",
                        use_container_width=True,
                    ):
                        try:
                            if not exclude_confirmed:
                                raise ValueError("Marque a confirmação de exclusão.")
                            exclude_document(analysis, source_index, engine)
                            st.success("Documento excluído deste lote. O arquivo original no computador não foi apagado.")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))

    if blocked:
        st.markdown("#### Pacotes UPSEG que precisam de conferência")
        for package_index, package_item, package_row in blocked:
            with st.expander(
                f"{package_item.get('employee') or 'Colaborador não identificado'} — "
                f"{package_item.get('attendance_type') or 'Atendimento não identificado'} — "
                f"{package_item.get('date') or 'Data não identificada'}",
                expanded=False,
            ):
                source_files = []
                for raw_path in package_item.get("source_files", []):
                    try:
                        source_files.append(_safe_pdf_path(str(raw_path), engine))
                    except Exception:
                        continue
                st.caption(str(package_row.get("Resultado") or "Pacote aguardando conferência."))
                st.write(
                    f"**Documentos do pacote:** {len(source_files)} · "
                    f"**Laudos distintos reconhecidos:** {len(package_item.get('exam_sources', []))}"
                )
                if source_files:
                    path_options = [str(path) for path in source_files]
                    selected_path = st.selectbox(
                        "Visualizar PDF do pacote",
                        options=path_options,
                        format_func=lambda value: Path(value).name,
                        key=f"manual_blocked_source_{run_id}_{package_index}",
                    )
                    _render_pdf_preview(
                        st, engine, Path(selected_path), f"{run_id}_blocked_{package_index}"
                    )
                else:
                    st.error("Os PDFs originais deste pacote não estão disponíveis nesta execução.")

                if _quantity_blocked(package_item, package_row):
                    manual_confirmed = st.checkbox(
                        "Conferi os PDFs acima e confirmo que pertencem ao funcionário e atendimento indicados.",
                        key=f"manual_confirm_package_{run_id}_{package_index}",
                    )
                    if st.button(
                        "CONFIRMAR ESTE PACOTE MANUALMENTE",
                        type="primary",
                        key=f"manual_release_package_{run_id}_{package_index}",
                        use_container_width=True,
                    ):
                        try:
                            confirm_blocked_package(
                                analysis, package_index, manual_confirmed
                            )
                            st.success("Pacote liberado após sua conferência manual. O checklist continuará exibindo eventuais exames faltantes.")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))
                else:
                    st.info(
                        "Este pacote possui outro bloqueio além da quantidade de laudos. "
                        "Ele não pode ser liberado por confirmação simples; revise a associação de data/identidade ou exclua o pacote se estiver incorreto."
                    )

                delete_package_confirmed = st.checkbox(
                    "Confirmo que este pacote está incorreto e deve ser retirado deste lote.",
                    key=f"manual_confirm_delete_package_{run_id}_{package_index}",
                )
                if st.button(
                    "EXCLUIR PACOTE DO LOTE",
                    key=f"manual_exclude_package_{run_id}_{package_index}",
                    use_container_width=True,
                ):
                    try:
                        if not delete_package_confirmed:
                            raise ValueError("Marque a confirmação de exclusão.")
                        exclude_package(analysis, package_index)
                        st.success("Pacote excluído deste lote. Os arquivos originais no computador não foram apagados.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

    if not pending and not blocked:
        st.success("Nenhum documento precisa de decisão manual neste lote.")

    remaining = unresolved_count(analysis)
    if remaining:
        st.warning(
            f"Restam {remaining} item(ns) sem decisão. Para gerar o ZIP final, associe ao prontuário correto, "
            "confirme manualmente o pacote ou exclua o item do lote."
        )
    else:
        st.success("Central concluída: todos os documentos estão associados, confirmados ou excluídos.")
