from __future__ import annotations

from pathlib import Path
import hashlib


def _safe_pdf_path(raw_path: str, engine) -> Path:
    """Resolve um PDF do lote, inclusive quando o provedor recriou caminhos temporários."""
    raw = Path(raw_path)
    allowed_roots = [Path(engine.ENTRY_DIR).resolve(), Path(engine.PENDING_DIR).resolve()]
    try:
        path = raw.resolve()
    except OSError:
        path = raw
    if any(path == root or root in path.parents for root in allowed_roots):
        if path.is_file() and path.suffix.lower() == ".pdf":
            return path

    # Recuperação segura por nome: procura somente dentro das duas pastas do lote.
    # Nunca aceita caminhos externos fornecidos pelo conteúdo do PDF/CSV.
    filename = raw.name
    if filename:
        for root in allowed_roots:
            if not root.is_dir():
                continue
            try:
                for candidate in root.rglob(filename):
                    resolved = candidate.resolve()
                    if (resolved == root or root in resolved.parents) and resolved.is_file() and resolved.suffix.lower() == ".pdf":
                        return resolved
            except OSError:
                continue
    raise FileNotFoundError(
        f"O PDF original '{filename or raw_path}' não foi localizado nas pastas temporárias desta execução. "
        "O item continuará visível na Central, mas será necessário reenviar o mesmo arquivo para visualizá-lo."
    )


def _item_pdf_path(item: dict, engine) -> Path:
    """Tenta todas as referências de origem do item e recupera pelo nome dentro do lote."""
    candidates = []
    if item.get("source"):
        candidates.append(str(item["source"]))
    candidates.extend(str(value) for value in (item.get("source_files") or []) if value)
    last_error = None
    for raw_path in dict.fromkeys(candidates):
        try:
            return _safe_pdf_path(raw_path, engine)
        except Exception as exc:
            last_error = exc
    if last_error:
        raise last_error
    raise FileNotFoundError("O item não contém referência ao PDF original.")


def _restore_single_pdf_from_upload(st, item: dict, item_index: int, engine, run_id: str) -> Path | None:
    """Restaura um PDF individual perdido no diretório temporário, validando nome e SHA-256."""
    source_files = [str(value) for value in (item.get("source_files") or []) if value]
    raw_source = str(item.get("source") or (source_files[0] if len(source_files) == 1 else ""))
    expected_name = Path(raw_source).name if raw_source else ""
    expected_hash = str(item.get("sha256") or "").strip().lower()

    if not raw_source or not expected_name or len(source_files) > 1:
        st.warning(
            "Este item reúne mais de um PDF ou não possui uma referência individual. "
            "A recuperação automática por reenvio ainda não pode validar esse conjunto."
        )
        return None
    if len(expected_hash) != 64 or any(char not in "0123456789abcdef" for char in expected_hash):
        st.error(
            "Não existe uma impressão digital SHA-256 individual válida para este item. "
            "Por segurança, não vou aceitar um PDF sem conseguir confirmar que é exatamente o analisado."
        )
        return None

    st.caption(
        f"Reenvie o PDF original: **{expected_name}**. "
        "O arquivo só será aceito se o nome e o conteúdo forem idênticos ao PDF analisado."
    )
    uploaded = st.file_uploader(
        "Reenviar PDF original para conferência",
        type=["pdf"],
        key=f"manual_recover_upload_{run_id}_{item_index}",
    )
    if uploaded is None:
        return None

    uploaded_name = str(uploaded.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    if uploaded_name.casefold() != expected_name.casefold():
        st.error(
            f"Nome diferente do esperado. Envie exatamente **{expected_name}**; "
            f"o arquivo recebido foi **{uploaded_name or 'sem nome'}**."
        )
        return None

    data = uploaded.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_hash:
        st.error(
            "O conteúdo deste PDF não corresponde ao arquivo que foi analisado neste lote "
            "(SHA-256 diferente). Nenhuma substituição foi feita."
        )
        return None
    if not data.startswith(b"%PDF"):
        st.error("O arquivo enviado não possui uma assinatura PDF válida.")
        return None

    entry_root = Path(engine.ENTRY_DIR).resolve()
    recovery_root = (entry_root / "_RECUPERADOS").resolve()
    if entry_root not in recovery_root.parents:
        raise ValueError("Diretório de recuperação fora da pasta de entrada.")
    recovery_root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(expected_name).name
    destination = recovery_root / f"{digest[:16]}_{safe_name}"
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise FileExistsError("Já existe um arquivo de recuperação com conteúdo diferente.")
    else:
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
            temporary.replace(destination)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    old_paths = {raw_source, *source_files}
    item["source"] = str(destination)
    if source_files:
        item["source_files"] = [
            str(destination) if value in old_paths else value
            for value in source_files
        ]
    else:
        item["source_files"] = [str(destination)]
    for key in ("exam_sources", "duplicate_sources"):
        values = item.get(key)
        if isinstance(values, list):
            item[key] = [
                str(destination) if str(value) in old_paths else value
                for value in values
            ]
    item["recovered_upload_sha256"] = digest
    item["recovered_upload_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")
    return destination


def _date_outside_aso_window(document_date: str, aso_date: str, engine) -> int | None:
    """Retorna o desvio em dias quando o exame está fora da janela de 3 dias."""
    if not document_date or not aso_date:
        return None
    delta = engine._signed_date_difference_days(str(document_date), str(aso_date))
    if delta is None or abs(delta) <= engine.ASO_EXAM_DATE_WINDOW_DAYS:
        return None
    return delta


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


def _only_quantity_block(item: dict) -> bool:
    """True quando os bloqueios-base são vazios ou exclusivamente a quantidade mínima de laudos."""
    errors = [str(value).casefold() for value in (item.get("date_review_base_errors") or []) if str(value).strip()]
    return all("quantidade suficiente de laudos distintos" in value for value in errors)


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
        and _only_quantity_block(item)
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
        if item.get("manual_is_aso"):
            continue
        if item.get("is_upseg_group") and item.get("aso_source"):
            continue
        try:
            path = _item_pdf_path(item, engine)
        except Exception:
            continue
        if str(path) in seen_paths:
            continue
        seen_paths.add(str(path))
        result.append((index, item, path))
    return result


def _manual_aso_documents(analysis: dict, engine) -> list[tuple[int, dict, Path]]:
    """ASOs isolados com identificação parcial, disponíveis para montagem manual."""
    result = []
    for index, item in enumerate(analysis.get("items", [])):
        if not item.get("manual_is_aso") or item.get("ready"):
            continue
        if item.get("manual_attached_to") is not None or item.get("manual_excluded"):
            continue
        try:
            path = _item_pdf_path(item, engine)
        except Exception:
            continue
        result.append((index, item, path))
    return result


def _item_single_pdf(item: dict, engine) -> Path:
    try:
        return _item_pdf_path(item, engine)
    except Exception as exc:
        raise ValueError(f"Não foi possível localizar o PDF selecionado: {exc}") from exc


def _manual_attachable_documents(analysis: dict, engine) -> list[tuple[int, dict, Path]]:
    """PDFs individuais ainda disponíveis nesta execução, inclusive os prontos para movimento individual."""
    result = []
    seen = set()
    for index, item in enumerate(analysis.get("items", [])):
        if (
            item.get("manual_is_aso")
            or item.get("manual_excluded")
            or item.get("manual_attached_to") is not None
        ):
            continue
        # Não ofereça um pacote UPSEG já composto como se fosse um laudo individual.
        if item.get("is_upseg_group") and item.get("aso_source"):
            continue
        try:
            path = _item_pdf_path(item, engine)
        except Exception:
            continue
        if str(path) in seen:
            continue
        seen.add(str(path))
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
    engine,
    confirm_outside_window: bool = False,
) -> None:
    """Anexa um PDF à mão; datas fora da janela exigem confirmação explícita e ficam registradas."""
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
    source_date = source_item.get("manual_date") or source_item.get("date") or ""
    target_date = target_item.get("date") or ""
    outside_delta = _date_outside_aso_window(source_date, target_date, engine)
    if outside_delta is not None and not confirm_outside_window:
        direction = "depois" if outside_delta > 0 else "antes"
        raise ValueError(
            f"A data do documento está {abs(outside_delta)} dia(s) {direction} da data do ASO, "
            f"fora da janela automática de {engine.ASO_EXAM_DATE_WINDOW_DAYS} dias. "
            "Para anexar mesmo assim, confirme a exceção de data na Central."
        )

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

    attachment = {
        "filename": source_path.name,
        "path": str(source_path),
        "confirmed_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "pages": page_count,
        "outside_date_window": outside_delta is not None,
        "date_delta_days": outside_delta,
    }
    target_item["manual_attachments"] = list(target_item.get("manual_attachments", []))
    target_item["manual_attachments"].append(attachment)

    date_exceptions = list(target_item.get("manual_date_window_exceptions", []))
    exception_label = ""
    if outside_delta is not None:
        direction = "depois" if outside_delta > 0 else "antes"
        exception_label = f"{source_path.name} ({abs(outside_delta)} dia(s) {direction} do ASO)"
        exception = {
            "filename": source_path.name,
            "path": str(source_path),
            "document_date": str(source_date),
            "aso_date": str(target_date),
            "delta_days": outside_delta,
            "confirmed_at": attachment["confirmed_at"],
            "confirmed_manually": True,
        }
        date_exceptions.append(exception)
        target_item["manual_date_window_exceptions"] = date_exceptions
        target_row["Documentos associados fora da janela de 3 dias"] = " | ".join(
            f"{entry['filename']} ({abs(int(entry['delta_days']))} dia(s) "
            f"{'depois' if int(entry['delta_days']) > 0 else 'antes'} do ASO)"
            for entry in date_exceptions
        )
        target_row["Status da associação por data"] = (
            f"EXCEÇÃO MANUAL CONFIRMADA — {len(date_exceptions)} documento(s) fora da janela de 3 dias"
        )
    else:
        target_row.setdefault("Documentos associados fora da janela de 3 dias", "Nenhum")

    target_row["Arquivos originais do pacote"] = " | ".join(Path(value).name for value in source_files)
    target_row["PDFs originais consolidados"] = len(exam_sources)
    target_row["Páginas analisadas"] = int(target_row.get("Páginas analisadas", 0) or 0) + page_count
    current_note = str(target_row.get("Correspondências para conferência", "") or "").strip()
    note = f"Documento anexado manualmente na Central: {source_path.name}"
    if outside_delta is not None:
        note += (
            f" — EXCEÇÃO DE DATA: {abs(outside_delta)} dia(s) {('depois' if outside_delta > 0 else 'antes')} "
            "do ASO, confirmada manualmente"
        )
    target_row["Correspondências para conferência"] = "; ".join(
        value for value in (current_note, note) if value
    )

    # Se o único bloqueio era a quantidade mínima de dois PDFs de laudo,
    # o segundo PDF agora libera o pacote. O checklist continua mostrando
    # eventuais exames ainda não localizados.
    if not target_item.get("ready") and len(exam_sources) >= 2:
        target_item["ready"] = True
    ready_prefix = (
        "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO"
        if target_item.get("ready")
        else "CONFERIR — documento anexado, mas o pacote ainda tem outro bloqueio"
    )
    if outside_delta is not None and target_item.get("ready"):
        target_row["Resultado"] = ready_prefix + " — COM EXCEÇÃO MANUAL DE DATA"
    else:
        target_row["Resultado"] = (
            ready_prefix + " — documento anexado manualmente na Central"
            if target_item.get("ready") else ready_prefix
        )
    target_row["Destino final"] = (
        f"PRONTUARIO + ASO — {target_item.get('employee', '')} / "
        f"{target_item.get('attendance_type', '')} / {target_item.get('date', '')}"
    )

    source_item["manual_attached_to"] = int(target_index)
    source_item["manual_attachment_note"] = {
        "filename": source_path.name,
        "outside_date_window": outside_delta is not None,
        "date_delta_days": outside_delta,
    }
    source_row["Resultado"] = (
        f"ANEXADO MANUALMENTE AO PRONTUÁRIO DE {target_item.get('employee', '')}"
        + (f" — EXCEÇÃO DE DATA CONFIRMADA ({abs(outside_delta)} DIAS)" if outside_delta is not None else "")
    )
    source_row["Destino final"] = (
        f"Incluído no prontuário de {target_item.get('employee', '')} — "
        f"{target_item.get('attendance_type', '')} — {target_item.get('date', '')}"
    )
    if outside_delta is not None:
        source_row["Status da associação por data"] = (
            f"EXCEÇÃO MANUAL CONFIRMADA — exame a {abs(outside_delta)} dia(s) do ASO"
        )
        source_row["Documentos associados fora da janela de 3 dias"] = exception_label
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
        and _only_quantity_block(item)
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


def create_manual_package(
    analysis: dict,
    aso_index: int,
    exam_document_indices: list[int],
    employee_cpf: str,
    attendance_type: str,
    aso_date: str,
    confirmed: bool,
    engine,
    confirm_outside_window: bool = False,
) -> int:
    """Monta um pacote UPSEG; laudos fora da janela exigem exceção manual explícita."""
    if not confirmed:
        raise ValueError("Confirme que conferiu o ASO, o funcionário, o atendimento e os laudos.")
    if not employee_cpf:
        raise ValueError("Selecione o colaborador no cadastro Benner.")
    if not attendance_type:
        raise ValueError("Selecione o tipo de atendimento.")
    if not exam_document_indices:
        raise ValueError("Selecione pelo menos um laudo/documento para o prontuário.")

    items = analysis.get("items", [])
    results = analysis.get("results", [])
    if aso_index < 0 or aso_index >= len(items):
        raise ValueError("ASO selecionado não existe mais nesta análise.")
    aso_item = items[aso_index]
    if not aso_item.get("manual_is_aso") or aso_item.get("ready"):
        raise ValueError("O documento selecionado não é um ASO isolado disponível para montagem manual.")
    if aso_item.get("manual_attached_to") is not None or aso_item.get("manual_excluded"):
        raise ValueError("Este ASO já foi resolvido na Central.")

    date_tokens = engine.parse_date_tokens(str(aso_date or ""))
    if len(set(date_tokens)) != 1:
        raise ValueError("Informe uma única data válida para o atendimento (DD/MM/AAAA).")
    from datetime import datetime
    date_display = datetime.strptime(date_tokens[0], "%Y-%m-%d").strftime("%d.%m.%Y")

    collaborator = engine.get_collaborator(employee_cpf)
    if not collaborator:
        raise ValueError("O CPF selecionado não foi encontrado no Benner. Atualize a planilha e tente novamente.")
    employee_name = str(collaborator[0]).strip()
    employee, folder_name = engine.get_or_create_local_person(
        "CPF:" + employee_cpf, employee_cpf, employee_name, "BENNER_CONFIRMACAO_MANUAL"
    )
    resolved_folder, folder_reason = engine.resolve_existing_dossier_folder(
        employee_cpf, employee, folder_name
    )
    if not resolved_folder:
        raise ValueError(folder_reason or "Não foi possível validar a pasta oficial do colaborador.")
    folder_name = resolved_folder

    aso_path = _item_single_pdf(aso_item, engine)
    selected_doc_paths = []
    selected_doc_items = []
    manual_date_exceptions = []
    for doc_index in dict.fromkeys(int(value) for value in exam_document_indices):
        if doc_index < 0 or doc_index >= len(items):
            raise ValueError("Um dos documentos selecionados não existe mais nesta análise.")
        doc_item = items[doc_index]
        if (
            doc_index == aso_index
            or (doc_item.get("is_upseg_group") and doc_item.get("aso_source"))
            or doc_item.get("manual_is_aso")
            or doc_item.get("manual_attached_to") is not None
            or doc_item.get("manual_excluded")
        ):
            raise ValueError("Um dos documentos selecionados não está disponível para associação manual.")
        doc_path = _item_single_pdf(doc_item, engine)
        document_date = doc_item.get("manual_date") or doc_item.get("date") or ""
        outside_delta = _date_outside_aso_window(document_date, date_display, engine)
        if outside_delta is not None:
            if not confirm_outside_window:
                direction = "depois" if outside_delta > 0 else "antes"
                raise ValueError(
                    f"O documento {doc_path.name} está {abs(outside_delta)} dia(s) {direction} do ASO, "
                    f"fora da janela automática de {engine.ASO_EXAM_DATE_WINDOW_DAYS} dias. "
                    "Confirme a exceção de data na Central para incluí-lo manualmente."
                )
            manual_date_exceptions.append({
                "filename": doc_path.name,
                "path": str(doc_path.resolve()),
                "document_date": str(document_date),
                "aso_date": date_display,
                "delta_days": outside_delta,
                "confirmed_manually": True,
            })
        if doc_path == aso_path:
            raise ValueError("O ASO não pode ser incluído novamente como laudo.")
        if doc_path not in selected_doc_paths:
            selected_doc_paths.append(doc_path)
            selected_doc_items.append((doc_index, doc_item))

    # Impede que o mesmo PDF seja incluído duas vezes, mesmo com nomes diferentes.
    seen_hashes = {engine.file_sha256(aso_path)}
    for path in selected_doc_paths:
        digest = engine.file_sha256(path)
        if digest in seen_hashes:
            raise ValueError(f"Documento duplicado no pacote: {path.name}")
        seen_hashes.add(digest)

    request_details = aso_item.get("manual_requested_exam_details") or {
        "available": False, "reliable": False, "state": "sem_lista",
        "keys": set(), "unmapped": [], "labels": [],
        "reason": "Não foi possível ler a lista de exames marcados no ASO."
    }
    checklist_docs = []
    total_exam_pages = 0
    for _doc_index, doc_item in selected_doc_items:
        doc_path = _item_single_pdf(doc_item, engine)
        total_exam_pages += _pdf_page_count(doc_path, engine)
        checklist_docs.append({
            "_from_pending_index": True,
            "checklist_exam_keys": set(doc_item.get("manual_checklist_exam_keys", set())),
            "exam_keys": set(doc_item.get("manual_exam_keys", set())),
            "clinical_form": bool(doc_item.get("manual_clinical_form")),
            "visual_radiography_candidate": bool(doc_item.get("manual_visual_radiography_candidate")),
        })
    checklist = engine.compare_aso_exam_checklist(request_details, checklist_docs)

    source_paths = [str(path.resolve()) for path in [aso_path] + selected_doc_paths]
    exam_sources = [str(path.resolve()) for path in selected_doc_paths]
    new_index = len(items)
    new_row_index = len(results)
    employee_root = engine.DOSSIER_DIR / engine.safe_filename(folder_name)
    attendance_folder = engine.attendance_folder_path(employee_root, attendance_type, date_display)
    prontuario_dest = attendance_folder / f"PRONTUARIO - {engine.safe_filename(folder_name)} - {date_display}.pdf"
    aso_dest = attendance_folder / f"ASO - {engine.safe_filename(folder_name)} - {date_display}.pdf"

    requested = "; ".join(checklist.get("requested", []))
    found = "; ".join(checklist.get("found", []))
    missing = "; ".join(checklist.get("missing", []))
    uncertain = "; ".join(checklist.get("uncertain", []))
    date_exception_labels = [
        f"{entry['filename']} ({abs(int(entry['delta_days']))} dia(s) "
        f"{'depois' if int(entry['delta_days']) > 0 else 'antes'} do ASO)"
        for entry in manual_date_exceptions
    ]
    all_exam_keys = set()
    for _doc_index, doc_item in selected_doc_items:
        all_exam_keys.update(set(doc_item.get("manual_exam_keys", set())))

    row = {
        "Arquivo original": f"PACOTE CLÍNICO — {employee} — MONTADO MANUALMENTE",
        "Arquivos originais do pacote": " | ".join(Path(path).name for path in source_paths),
        "Tipo identificado": "PACOTE CLÍNICO MONTADO MANUALMENTE",
        "Tipo de atendimento": attendance_type,
        "Critério de classificação": "ASO selecionado no cadastro Benner e laudos escolhidos/confirmados manualmente na Central.",
        "Tipos de exames detectados": ", ".join(sorted(all_exam_keys)),
        "Páginas analisadas": total_exam_pages + _pdf_page_count(aso_path, engine),
        "Páginas com ASO": 1,
        "ASO no prontuário": "ASO separado; não entra no prontuário consolidado",
        "ASO separado": "SIM — pacote montado manualmente",
        "Destino do ASO separado": str(aso_dest),
        "Erro ao separar ASO": "",
        "Colaborador": employee,
        "CPF mascarado": engine.mask_cpf(employee_cpf),
        "Identificação": "Funcionário escolhido no cadastro Benner e confirmado manualmente.",
        "Data no nome": date_display,
        "Origem da data": "Data confirmada manualmente a partir do ASO.",
        "Método de leitura": "OCR assistivo + conferência manual",
        "Exames marcados no ASO": requested,
        "Exames localizados nos PDFs associados": found,
        "Exames não localizados": missing,
        "Correspondências para conferência": uncertain,
        "Status da conferência de exames": checklist.get("summary", "Checklist não disponível."),
        "Status da associação por data": (
            "PACOTE MONTADO MANUALMENTE — EXCEÇÃO DE DATA CONFIRMADA"
            if manual_date_exceptions else
            "PACOTE MONTADO MANUALMENTE — datas revisadas pelo usuário"
        ),
        "Documentos associados fora da janela de 3 dias": " | ".join(date_exception_labels) if date_exception_labels else "Nenhum",
        "Resultado": (
            "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO — PACOTE MONTADO MANUALMENTE"
            + (" — CONTÉM EXAME(S) FORA DA JANELA DE 3 DIAS" if manual_date_exceptions else "")
        ),
        "Destino final": f"{prontuario_dest} + {aso_dest}",
        "Pacote criado manualmente": "SIM",
        "Justificativa manual": (
            "ASO e laudos visualizados e selecionados na Central."
            + (" O usuário confirmou explicitamente a inclusão de exame(s) fora da janela automática de 3 dias." if manual_date_exceptions else "")
        ),
    }
    results.append(row)
    package_item = {
        "source": str(aso_path),
        "ready": True,
        "folder_name": folder_name,
        "doc_type": "PRONTUARIO",
        "employee": employee,
        "date": date_display,
        "attendance_type": attendance_type,
        "attendance_source": "Confirmado manualmente na Central",
        "row_index": new_row_index,
        "sha256": hashlib.sha256("|".join(engine.file_sha256(Path(path)) for path in source_paths).encode("utf-8")).hexdigest(),
        "aso_candidates": [],
        "extract_aso_pages": [],
        "exam_checklist": checklist,
        "is_upseg_group": True,
        "source_files": source_paths,
        "exam_sources": exam_sources,
        "aso_source": str(aso_path),
        "duplicate_sources": [],
        "source_count": len(source_paths),
        "unique_pages": total_exam_pages,
        "manual_package_approved": True,
        "manual_package_note": "Montado manualmente após visualização e confirmação do usuário.",
        "manual_date_window_exceptions": manual_date_exceptions,
    }
    items.append(package_item)

    for child_index in [aso_index] + [index for index, _ in selected_doc_items]:
        child = items[child_index]
        child["manual_attached_to"] = new_index
        child["manual_attachment_note"] = {
            "filename": Path(child.get("source", "")).name,
            "manual_package": new_index,
        }
        child_row = _row_for_item(analysis, child)
        child_row["Resultado"] = f"INCLUÍDO EM PACOTE MONTADO MANUALMENTE — {employee}"
        child_row["Destino final"] = (
            f"Incluído no prontuário de {employee} — {attendance_type} — {date_display}"
        )
        child_exception = next(
            (entry for entry in manual_date_exceptions if Path(entry["path"]).resolve() == Path(child.get("source", "")).resolve()),
            None,
        )
        if child_exception:
            delta = int(child_exception["delta_days"])
            child_row["Status da associação por data"] = (
                f"EXCEÇÃO MANUAL CONFIRMADA — exame a {abs(delta)} dia(s) "
                f"{'depois' if delta > 0 else 'antes'} do ASO"
            )
            child_row["Documentos associados fora da janela de 3 dias"] = (
                f"{child_exception['filename']} ({abs(delta)} dia(s) "
                f"{'depois' if delta > 0 else 'antes'} do ASO)"
            )

    _update_analysis_counts(analysis)
    return new_index


def _quantity_blocked(item: dict, row: dict) -> bool:
    reason = str(row.get("Resultado", "")).upper()
    return (
        item.get("is_upseg_group")
        and item.get("aso_source")
        and not item.get("ready")
        and "QUANTIDADE SUFICIENTE DE LAUDOS" in reason
        and not item.get("date_review_required")
        and _only_quantity_block(item)
        and bool(item.get("employee") and item.get("date") and item.get("attendance_type"))
        and len(item.get("exam_sources", [])) >= 1
    )


def render_manual_review(st, analysis: dict, engine, run_id: str) -> None:
    manual_asos = _manual_aso_documents(analysis, engine)
    pending = _pending_documents(analysis, engine)
    attachable_documents = _manual_attachable_documents(analysis, engine)
    targets = _package_targets(analysis)
    blocked = _blocked_packages(analysis)
    unresolved = unresolved_count(analysis)

    st.divider()
    st.subheader("Central de Conferência")
    st.caption(
        "Visualize os PDFs, confira a pessoa e o atendimento e escolha: juntar a um prontuário existente, "
        "montar um pacote a partir de um ASO ou excluir do lote."
    )
    st.metric("Itens aguardando decisão", unresolved)

    # Montagem manual quando o ASO foi lido parcialmente e não gerou uma âncora automática.
    if manual_asos:
        st.markdown("#### Montar prontuário manualmente a partir de um ASO")
        st.info(
            "Selecione o funcionário no Benner, confirme o tipo e a data do atendimento e escolha os laudos. "
            "A montagem será feita pelo mesmo mecanismo que gera os prontuários automáticos."
        )
        aso_indices = [entry[0] for entry in manual_asos]
        aso_labels = {
            entry[0]: f"{entry[2].name} — {entry[1].get('manual_name') or 'nome não reconhecido'}"
            for entry in manual_asos
        }
        selected_aso_index = st.selectbox(
            "ASO para montar o pacote",
            options=aso_indices,
            format_func=lambda value: aso_labels[value],
            key=f"manual_build_aso_{run_id}",
        )
        aso_item = analysis["items"][int(selected_aso_index)]
        aso_path = _item_single_pdf(aso_item, engine)
        left, right = st.columns([1.1, 1])
        with left:
            _render_pdf_preview(st, engine, aso_path, f"{run_id}_manual_aso_{selected_aso_index}")
            st.download_button(
                "BAIXAR ASO ORIGINAL",
                data=aso_path.read_bytes(),
                file_name=aso_path.name,
                mime="application/pdf",
                key=f"manual_download_aso_{run_id}_{selected_aso_index}",
                use_container_width=True,
            )
        with right:
            st.write("**Dados extraídos pelo sistema (podem estar incompletos)**")
            st.write(f"Nome lido: {aso_item.get('manual_name') or 'não identificado'}")
            raw_cpf = aso_item.get("manual_cpf") or ""
            st.write(f"CPF lido: {engine.mask_cpf(raw_cpf) if raw_cpf else 'não identificado'}")
            st.write(f"Data lida: {aso_item.get('manual_date') or 'não identificada'}")
            st.write(f"Atendimento lido: {aso_item.get('manual_attendance_type') or 'não identificado'}")

        search_default = str(aso_item.get("manual_name") or "")
        search_query = st.text_input(
            "Pesquisar funcionário no Benner",
            value=search_default,
            key=f"manual_benner_search_{run_id}_{selected_aso_index}",
        )
        collaborators = engine.search_collaborators(search_query, limit=60) if len(search_query.strip()) >= 2 else []
        if collaborators:
            collaborator_labels = {
                index: f"{entry['name']} — CPF {engine.mask_cpf(entry['cpf'])}"
                for index, entry in enumerate(collaborators)
            }
            selected_collaborator_index = st.selectbox(
                "Funcionário confirmado",
                options=list(collaborator_labels),
                format_func=lambda value: collaborator_labels[value],
                key=f"manual_benner_person_{run_id}_{selected_aso_index}",
            )
            selected_collaborator = collaborators[int(selected_collaborator_index)]
            attendance_options = [
                "ADMISSIONAL", "PERIÓDICO", "DEMISSIONAL",
                "RETORNO AO TRABALHO", "MUDANÇA DE RISCO",
            ]
            detected_attendance = str(aso_item.get("manual_attendance_type") or "").upper()
            attendance_index = attendance_options.index(detected_attendance) if detected_attendance in attendance_options else 0
            selected_attendance = st.selectbox(
                "Tipo de atendimento",
                options=attendance_options,
                index=attendance_index,
                key=f"manual_attendance_{run_id}_{selected_aso_index}",
            )
            selected_date = st.text_input(
                "Data do ASO (DD/MM/AAAA)",
                value=str(aso_item.get("manual_date") or ""),
                key=f"manual_date_{run_id}_{selected_aso_index}",
            )
            date_eligible_exam_docs = []
            date_outside_exam_docs = []
            available_exam_docs = []
            for index, item, path in attachable_documents:
                if index == selected_aso_index or item.get("manual_is_aso"):
                    continue
                document_date = item.get("manual_date") or item.get("date") or ""
                outside_delta = _date_outside_aso_window(document_date, selected_date, engine)
                entry = (index, item, path, outside_delta)
                available_exam_docs.append(entry)
                if outside_delta is not None:
                    date_outside_exam_docs.append(entry)
                else:
                    date_eligible_exam_docs.append(entry)
            if date_outside_exam_docs:
                st.warning(
                    f"{len(date_outside_exam_docs)} documento(s) têm data a mais de "
                    f"{engine.ASO_EXAM_DATE_WINDOW_DAYS} dias do ASO. Eles agora aparecem na seleção para "
                    "associação manual, mas exigem confirmação específica e ficarão destacados no relatório."
                )
            if available_exam_docs:
                document_labels = {
                    index: (
                        f"{path.name} — {analysis['results'][int(item['row_index'])].get('Colaborador') or item.get('manual_name') or 'identidade não confirmada'}"
                        + (f" — data {item.get('manual_date') or item.get('date')}" if item.get('manual_date') or item.get('date') else " — data não lida")
                        + (
                            f" — FORA DA JANELA ({abs(outside_delta)} dias {'depois' if outside_delta > 0 else 'antes'} do ASO)"
                            if outside_delta is not None else ""
                        )
                    )
                    for index, item, path, outside_delta in available_exam_docs
                }
                selected_document_indices = st.multiselect(
                    "Laudos/documentos que pertencem a este prontuário",
                    options=[entry[0] for entry in available_exam_docs],
                    format_func=lambda value: document_labels[value],
                    key=f"manual_exam_docs_{run_id}_{selected_aso_index}",
                )
            else:
                selected_document_indices = []
                st.warning("Não há PDFs individuais disponíveis para selecionar neste lote.")

            selected_index_set = {int(value) for value in selected_document_indices}
            selected_outside_documents = [
                entry for entry in date_outside_exam_docs if entry[0] in selected_index_set
            ]
            outside_date_confirmed = not selected_outside_documents
            if selected_outside_documents:
                selected_outside_labels = [
                    f"{entry[2].name}: {abs(int(entry[3]))} dia(s) {'depois' if entry[3] > 0 else 'antes'} do ASO"
                    for entry in selected_outside_documents
                ]
                st.warning("Exceção manual selecionada: " + " | ".join(selected_outside_labels))
                outside_date_confirmed = st.checkbox(
                    "Confirmo que conferi esses laudos e que eles pertencem ao mesmo atendimento, apesar de estarem fora da janela de 3 dias.",
                    key=f"manual_build_outside_date_confirm_{run_id}_{selected_aso_index}",
                )

            manual_confirmed = st.checkbox(
                "Conferi visualmente o ASO e os laudos e confirmo que pertencem a este funcionário e atendimento.",
                key=f"manual_build_confirm_{run_id}_{selected_aso_index}",
            )
            if st.button(
                "MONTAR PRONTUÁRIO COM ESTES DOCUMENTOS",
                type="primary",
                key=f"manual_build_create_{run_id}_{selected_aso_index}",
                use_container_width=True,
                disabled=bool(selected_outside_documents) and not outside_date_confirmed,
            ):
                try:
                    create_manual_package(
                        analysis,
                        int(selected_aso_index),
                        [int(value) for value in selected_document_indices],
                        str(selected_collaborator["cpf"]),
                        selected_attendance,
                        selected_date,
                        manual_confirmed,
                        engine,
                        confirm_outside_window=outside_date_confirmed,
                    )
                    st.success(
                        f"Pacote manual criado para {selected_collaborator['name']}. "
                        "O ASO e os documentos selecionados serão consolidados no ZIP final."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
        else:
            st.info("Digite pelo menos duas letras do nome ou parte do CPF para localizar o funcionário no Benner.")

        delete_aso_confirmed = st.checkbox(
            "Este ASO não pertence a nenhum atendimento deste lote; excluir do lote.",
            key=f"manual_aso_delete_confirm_{run_id}_{selected_aso_index}",
        )
        if st.button(
            "EXCLUIR ASO DO LOTE",
            key=f"manual_aso_delete_{run_id}_{selected_aso_index}",
            use_container_width=True,
        ):
            try:
                if not delete_aso_confirmed:
                    raise ValueError("Marque a confirmação de exclusão.")
                exclude_document(analysis, int(selected_aso_index), engine)
                st.success("ASO retirado deste lote. O arquivo original no computador não foi apagado.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    if pending:
        st.markdown("#### Documentos sem associação")
        st.caption("Cada documento pendente pode ser visualizado, baixado, associado a um prontuário ou excluído somente deste lote.")
        for source_index, source_item, source_path in pending:
            if source_item.get("manual_is_aso"):
                continue
            source_row = _row_for_item(analysis, source_item)
            title = f"{source_path.name} — {source_row.get('Colaborador') or source_item.get('manual_name') or 'colaborador não confirmado'}"
            with st.expander(title, expanded=False):
                left, right = st.columns([1.2, 1])
                with left:
                    _render_pdf_preview(st, engine, source_path, f"{run_id}_doc_{source_index}")
                    try:
                        st.download_button(
                            "BAIXAR PDF ORIGINAL",
                            data=source_path.read_bytes(),
                            file_name=source_path.name,
                            mime="application/pdf",
                            key=f"manual_download_pending_{run_id}_{source_index}",
                            use_container_width=True,
                        )
                    except OSError as exc:
                        st.error(f"Não foi possível preparar o download deste PDF: {exc}")
                with right:
                    st.write(f"**Identificação sugerida:** {source_row.get('Colaborador') or source_item.get('manual_name') or 'não identificada'}")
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
                        selected_target_item = analysis["items"][int(target_index)]
                        source_date = source_item.get("manual_date") or source_item.get("date") or ""
                        target_date = selected_target_item.get("date") or ""
                        outside_delta = _date_outside_aso_window(source_date, target_date, engine)
                        outside_date_confirmed = outside_delta is None
                        if outside_delta is not None:
                            direction = "depois" if outside_delta > 0 else "antes"
                            st.warning(
                                f"Este exame tem data {abs(outside_delta)} dia(s) {direction} do ASO. "
                                "A regra automática de 3 dias continua ativa; a Central permite esta exceção "
                                "somente com sua confirmação e vai destacá-la no relatório."
                            )
                            outside_date_confirmed = st.checkbox(
                                "Confirmo que este exame pertence ao mesmo atendimento, apesar da diferença de data.",
                                key=f"manual_attach_outside_window_confirm_{run_id}_{source_index}_{target_index}",
                            )
                        if st.button(
                            "JUNTAR AO PRONTUÁRIO",
                            type="primary",
                            key=f"manual_attach_{run_id}_{source_index}",
                            use_container_width=True,
                            disabled=outside_delta is not None and not outside_date_confirmed,
                        ):
                            try:
                                attach_pending_pdf(
                                    analysis,
                                    source_index,
                                    int(target_index),
                                    engine,
                                    confirm_outside_window=outside_date_confirmed,
                                )
                                if outside_delta is not None:
                                    st.success(
                                        f"Documento anexado com exceção manual de data ({abs(outside_delta)} dias). "
                                        "A ocorrência ficará destacada no relatório CSV."
                                    )
                                else:
                                    st.success("Documento anexado. Ele será incorporado ao prontuário no ZIP final.")
                                st.rerun()
                            except Exception as exc:
                                st.error(str(exc))
                    else:
                        st.info("Ainda não existe um prontuário com identidade e atendimento confirmados para receber este documento.")

                    if st.button(
                        "EXCLUIR DOCUMENTO DO LOTE",
                        key=f"manual_exclude_{run_id}_{source_index}",
                        use_container_width=True,
                    ):
                        try:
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
                    selected_pdf_path = Path(selected_path)
                    _render_pdf_preview(
                        st, engine, selected_pdf_path, f"{run_id}_blocked_{package_index}"
                    )
                    st.download_button(
                        "BAIXAR PDF SELECIONADO",
                        data=selected_pdf_path.read_bytes(),
                        file_name=selected_pdf_path.name,
                        mime="application/pdf",
                        key=f"manual_download_blocked_{run_id}_{package_index}",
                        use_container_width=True,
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

    remaining = unresolved_count(analysis)
    visible_indices = {entry[0] for entry in pending}
    visible_indices.update(entry[0] for entry in blocked)
    visible_indices.update(entry[0] for entry in manual_asos)
    hidden_unresolved = [
        (index, item) for index, item in enumerate(analysis.get("items", []))
        if not item.get("ready")
        and item.get("manual_attached_to") is None
        and not item.get("manual_excluded")
        and index not in visible_indices
    ]
    if hidden_unresolved:
        st.markdown("#### Pendências que precisam de recuperação")
        st.error(
            f"{len(hidden_unresolved)} item(ns) continuam sem decisão, mas não entraram nas listas normais da Central. "
            "Isso não será tratado como lote sem pendências."
        )
        for item_index, item in hidden_unresolved:
            row = _row_for_item(analysis, item)
            title = str(item.get("display_name") or row.get("Arquivo original") or f"Item {item_index + 1}")
            with st.expander(f"RECUPERAR — {title}", expanded=True):
                st.write(f"**Colaborador:** {row.get('Colaborador') or item.get('employee') or 'não identificado'}")
                st.write(f"**Tipo:** {row.get('Tipo identificado') or item.get('doc_type') or 'não identificado'}")
                st.write(f"**Motivo:** {row.get('Resultado') or 'não informado'}")
                try:
                    recovery_path = _item_pdf_path(item, engine)
                    _render_pdf_preview(st, engine, recovery_path, f"{run_id}_recovery_{item_index}")
                    st.download_button(
                        "BAIXAR PDF ORIGINAL",
                        data=recovery_path.read_bytes(),
                        file_name=recovery_path.name,
                        mime="application/pdf",
                        key=f"manual_download_recovery_{run_id}_{item_index}",
                        use_container_width=True,
                    )
                    st.info("O arquivo foi recuperado. Selecione o mesmo item na lista normal após atualizar a página.")
                except Exception as exc:
                    st.error(str(exc))
                    st.caption("A decisão permanece bloqueada para não permitir movimentação sem conferir o documento original.")
                    try:
                        restored_path = _restore_single_pdf_from_upload(
                            st, item, item_index, engine, run_id
                        )
                        if restored_path is not None:
                            st.success(
                                "PDF recuperado e validado com o arquivo analisado. "
                                "A Central vai reabrir este item com as opções normais de conferência."
                            )
                            st.rerun()
                    except Exception as recovery_exc:
                        st.error(f"Não foi possível recuperar o PDF: {recovery_exc}")

    if remaining == 0:
        st.success("Nenhum documento precisa de decisão manual neste lote.")

    if remaining:
        st.warning(
            f"Restam {remaining} item(ns) sem decisão. Para gerar o ZIP final, associe ao prontuário correto, "
            "monte manualmente um pacote a partir do ASO, confirme um pacote ou exclua o item do lote."
        )
    else:
        st.success("Central concluída: todos os documentos estão associados, confirmados ou excluídos.")
