from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path

import streamlit as st

from modules import engine, manual_review
from modules.web_utils import (
    MAX_PDF_FILES,
    ZIP_PART_TARGET_BYTES,
    build_output_archives,
    extract_document_zip,
    inspect_pdf_batch,
    load_continuity_archive,
    safe_read_file,
    stage_pdf_uploads,
)


# The v1.27 engine uses module-level paths. Serialize processing and re-apply
# the correct per-session workspace immediately before every engine operation.
ENGINE_LOCK = threading.Lock()
MAX_TOTAL_UPLOAD_BYTES = 300 * 1024 * 1024
MAX_TOTAL_PAGES = 15_000
DOWNLOAD_PART_BYTES = ZIP_PART_TARGET_BYTES

st.set_page_config(
    page_title="Organizador Medicina Web",
    page_icon="🩺",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
      .block-container {padding-top: 1.6rem; padding-bottom: 3rem; max-width: 1500px;}
      .main-title {font-size: 2rem; font-weight: 750; letter-spacing: -0.03em;}
      .subtle {color: #64748b; font-size: 0.92rem;}
      div[data-testid="stMetric"] {background: rgba(127,127,127,.06); padding: .8rem 1rem; border-radius: .8rem;}
      .security-note {border-left: 4px solid #d69e36; padding: .8rem 1rem; background: rgba(214,158,54,.09); border-radius: .35rem;}
    </style>
    """,
    unsafe_allow_html=True,
)


def _new_workspace() -> str:
    old_root = st.session_state.get("workspace_root")
    old_analysis = st.session_state.get("analysis")
    old_result = st.session_state.get("final_result")
    if old_root and old_analysis is not None and old_result is None:
        raise RuntimeError(
            "Existe uma análise aguardando confirmação. Confirme o resultado ou use 'Limpar sessão' antes de iniciar outro lote."
        )
    if old_root and old_analysis is not None and old_result is not None:
        raise RuntimeError(
            "Já existem ZIPs prontos nesta sessão. Baixe todas as partes dos dossiês e da continuidade; "
            "depois use 'Limpar sessão e arquivos temporários' antes de iniciar outro lote. Isso evita apagar resultados ainda não baixados."
        )
    if old_root:
        _cleanup_workspace(old_root)
    root = tempfile.mkdtemp(prefix="organizador_medicina_web_")
    engine.configure_workspace(root)
    return root


def _configure_session_workspace() -> Path:
    root = Path(st.session_state.workspace_root)
    engine.configure_workspace(root)
    return root


def _cleanup_workspace(path_value: str | None) -> None:
    if not path_value:
        return
    try:
        shutil.rmtree(path_value, ignore_errors=True)
    except Exception:
        pass


def _reset_session() -> None:
    _cleanup_workspace(st.session_state.get("workspace_root"))
    for key in (
        "workspace_root", "analysis", "analysis_mode", "final_result",
        "archive_result", "run_id", "last_benner_stats", "preflight",
        "benner_normal", "docs_normal", "benner_complement", "continuity_zip", "aso_complement",
    ):
        st.session_state.pop(key, None)


def _progress_callback(progress_bar, status_box, last_update: dict):
    def update(fraction: float, message: str) -> None:
        now = time.monotonic()
        fraction = max(0.0, min(1.0, float(fraction)))
        # Updating Streamlit for every OCR line costs time; throttle UI updates,
        # not the OCR engine or the processing itself.
        if now - last_update.get("time", 0.0) < 0.20 and fraction < 1.0:
            return
        last_update["time"] = now
        progress_bar.progress(fraction)
        status_box.caption(str(message)[:240])
    return update


def _import_benner(uploaded, workspace: Path) -> dict:
    target = workspace / "benner_atual.xlsx"
    with target.open("wb") as f:
        view = uploaded.getbuffer()
        for offset in range(0, len(view), 1024 * 1024):
            f.write(view[offset:offset + 1024 * 1024])
    return engine.import_benner_xlsx(target)


def _stage_input_uploads(uploads, workspace: Path) -> tuple[list[Path], list[str]]:
    staged: list[Path] = []
    warnings: list[str] = []
    for upload in uploads or []:
        suffix = Path(upload.name).suffix.lower()
        if suffix == ".pdf":
            staged.extend(stage_pdf_uploads([upload], engine.ENTRY_DIR))
        elif suffix == ".zip":
            extracted, skipped = extract_document_zip(upload, engine.ENTRY_DIR)
            staged.extend(extracted)
            warnings.extend(skipped)
        else:
            warnings.append(f"Formato ignorado: {upload.name}")
    if len(staged) > MAX_PDF_FILES:
        raise ValueError(f"Foram identificados {len(staged)} PDFs. O limite por lote é {MAX_PDF_FILES}.")
    return staged, warnings


def _check_upload_total(uploads) -> None:
    total = sum(int(getattr(item, "size", 0) or 0) for item in (uploads or []))
    if total > MAX_TOTAL_UPLOAD_BYTES:
        raise ValueError(
            f"O total dos arquivos selecionados é {total / 1024 / 1024:.1f} MB. "
            f"O limite operacional deste protótipo é {MAX_TOTAL_UPLOAD_BYTES / 1024 / 1024:.0f} MB por execução. "
            "Compacte os PDFs em um único ZIP ou divida o lote."
        )


def _confirm_and_generate(callback) -> tuple[dict, dict]:
    workspace = _configure_session_workspace()
    if not ENGINE_LOCK.acquire(blocking=False):
        raise RuntimeError("Outro usuário está executando processamento. Aguarde e tente novamente.")
    try:
        _configure_session_workspace()
        analysis = st.session_state.analysis
        result = engine.execute_movement_plan(analysis, progress_callback=callback)
        archives = build_output_archives(workspace, operation=st.session_state.analysis_mode)
        return result, archives
    finally:
        ENGINE_LOCK.release()


def _display_analysis_summary(analysis: dict) -> None:
    columns = st.columns(4)
    columns[0].metric("PDFs analisados", analysis.get("total", 0))
    columns[1].metric("Prontos para movimentar", analysis.get("ready", 0))
    columns[2].metric("Para conferência", analysis.get("review", 0))
    columns[3].metric("Novas identidades", analysis.get("new_people", 0))
    if analysis.get("upseg_group_count") is not None:
        st.caption(
            f"Pacotes clínicos UPSEG prontos: {analysis.get('upseg_group_count', 0)} · "
            f"PDFs de origem agrupados: {analysis.get('upseg_pdf_count', 0)} · "
            f"Duplicatas não incluídas: {analysis.get('upseg_duplicate_count', 0)}"
        )
    if analysis.get("exam_checklist_count"):
        st.caption(
            f"Checklists de ASO avaliados: {analysis.get('exam_checklist_count', 0)} · "
            f"Com alerta ou conferência: {analysis.get('exam_checklist_alert_count', 0)}"
        )
    alert_items = [
        item for item in analysis.get("items", [])
        if item.get("ready")
        and (item.get("exam_checklist") or {}).get("state") in {"faltando", "inconclusivo"}
    ]
    blocked_alert_items = [
        item for item in analysis.get("items", [])
        if not item.get("ready")
        and (item.get("exam_checklist") or {}).get("state") in {"faltando", "inconclusivo"}
    ]
    if alert_items:
        st.warning(
            f"POLÍTICA DO CHECKLIST: {len(alert_items)} pacote(s) com exame(s) ausente(s) ou "
            "correspondência inconclusiva PODERÃO SER MOVIMENTADOS com ressalva, desde que "
            "identidade, atendimento e associação estejam seguros. O dossiê não será apresentado como completo."
        )
        with st.expander("Ver pacotes que serão movimentados com ressalvas", expanded=False):
            results = analysis.get("results", [])
            for item in alert_items:
                row_index = item.get("row_index")
                row = results[int(row_index)] if row_index is not None and 0 <= int(row_index) < len(results) else {}
                checklist = item.get("exam_checklist") or {}
                st.markdown(
                    f"**{item.get('employee') or row.get('Colaborador') or 'Colaborador não identificado'}** — "
                    f"{item.get('attendance_type') or row.get('Tipo de atendimento') or 'Atendimento não identificado'} — "
                    f"{item.get('date') or row.get('Data no nome') or 'Data não identificada'}"
                )
                if checklist.get("missing"):
                    st.write("Exames não localizados: " + "; ".join(checklist.get("missing", [])))
                if checklist.get("uncertain"):
                    st.write("Correspondências inconclusivas: " + "; ".join(checklist.get("uncertain", [])))
                st.caption("A movimentação será permitida, mas o prontuário ficará marcado como COM RESSALVAS.")
    if blocked_alert_items:
        with st.expander(
            f"Pacotes com alerta de checklist que continuam bloqueados por outro motivo ({len(blocked_alert_items)})",
            expanded=True,
        ):
            results = analysis.get("results", [])
            for item in blocked_alert_items:
                row_index = item.get("row_index")
                row = results[int(row_index)] if row_index is not None and 0 <= int(row_index) < len(results) else {}
                st.markdown(
                    f"**{item.get('employee') or row.get('Colaborador') or 'Colaborador não identificado'}** — "
                    f"{item.get('attendance_type') or row.get('Tipo de atendimento') or 'Atendimento não identificado'}"
                )
                st.write("Bloqueio real: " + str(row.get("Resultado") or "conferência estrutural necessária"))
                st.caption("O alerta do checklist não é o motivo do bloqueio; resolva a pendência estrutural indicada.")
    if analysis.get("complement_mode"):
        st.caption(
            f"Pendências consultadas: {analysis.get('pending_total', 0)} · "
            f"Índices reutilizados: {analysis.get('pending_cache_reused', 0)} · "
            f"Documentos indexados nesta consulta: {analysis.get('pending_indexed_now', 0)} · "
            f"ASOs sem correspondência: {analysis.get('unmatched_asos', 0)}"
        )


def _date_review_widget_key(run_id: str, item_index: int, candidate_index: int) -> str:
    return f"date_review_{run_id}_{item_index}_{candidate_index}"


def _render_date_review_controls(analysis: dict) -> None:
    review_items = [
        (index, item) for index, item in enumerate(analysis.get("items", []))
        if item.get("date_review_candidates")
    ]
    if not review_items:
        return

    st.subheader("Associações com diferença de data — conferência obrigatória")
    st.warning(
        "O sistema encontrou laudos com diferença exata de 1 dia em relação ao ASO. "
        "A associação só será liberada se você confirmar manualmente cada divergência. "
        "Sem confirmação, os arquivos permanecerão em PENDENTES_CONFERENCIA."
    )
    approvals: dict[int, bool] = {}
    for item_index, item in review_items:
        all_checked = True
        with st.container(border=True):
            st.markdown(
                f"**{item.get('employee') or 'Colaborador não identificado'}** — "
                f"{item.get('attendance_type') or 'Atendimento não identificado'} — "
                f"ASO: {item.get('date') or 'data não identificada'}"
            )
            for candidate_index, candidate in enumerate(item.get("date_review_candidates", [])):
                delta = int(candidate.get("delta_days", 0) or 0)
                sign = "+1 dia" if delta > 0 else "-1 dia"
                st.caption(
                    f"Laudo: {candidate.get('filename')} · "
                    f"Data do laudo: {candidate.get('exam_date')} · "
                    f"Data do ASO: {candidate.get('aso_date')} · {sign} · "
                    f"Exame(s): {', '.join(candidate.get('exam_keys', [])) or 'não detalhado'}"
                )
                if candidate.get("birth_date_confirmed"):
                    st.caption(
                        f"Nascimento: {candidate.get('birth_date')} — corroborado por "
                        f"{candidate.get('birth_date_corroboration', 'documento do mesmo colaborador')}"
                    )
                if candidate.get("cpf_confirmed"):
                    st.caption("CPF explícito do laudo compatível com o ASO.")
                st.caption(f"Base de identidade: {candidate.get('identity_basis', 'conferência manual necessária')}")
                key = _date_review_widget_key(str(st.session_state.get("run_id", "run")), item_index, candidate_index)
                checked = st.checkbox(
                    "Confirmo que este laudo pertence a este atendimento, apesar da diferença de um dia.",
                    key=key,
                )
                all_checked = all_checked and checked
            approvals[item_index] = all_checked
            if all_checked and item.get("can_be_ready_after_date_review"):
                st.success("Todas as divergências deste pacote foram confirmadas. O pacote ficará pronto para a confirmação geral.")
            elif all_checked and item.get("date_review_base_errors"):
                st.error("A associação por data foi marcada, mas ainda existem outros bloqueios que impedem a liberação: "
                         + "; ".join(item.get("date_review_base_errors", [])))
            else:
                st.info("Aguardando confirmação manual. Este pacote permanecerá em pendências.")
    engine.apply_date_review_approvals(analysis, approvals)


def _display_review(analysis: dict) -> None:
    _render_date_review_controls(analysis)
    st.subheader("Revisão dos documentos")
    _display_analysis_summary(analysis)
    results = analysis.get("results", [])
    if results:
        preferred = [
            "Arquivo original", "Arquivos originais do pacote", "Tipo identificado",
            "Colaborador", "CPF mascarado", "Tipo de atendimento", "Data no nome",
            "Tipos de exames detectados", "Exames não localizados", "Divergências de data para conferência",
            "Status da associação por data", "Status da conferência de exames",
            "Identificação", "Resultado", "Destino final",
        ]
        columns = [c for c in preferred if any(c in row for row in results)]
        rows = [{key: row.get(key, "") for key in columns} for row in results]
        st.dataframe(rows, use_container_width=True, hide_index=True, height=440)
        csv_data = _rows_to_csv(results)
        st.download_button(
            "Baixar relatório preliminar CSV",
            data=csv_data,
            file_name="RELATORIO_PRELIMINAR_ORGANIZADOR.csv",
            mime="text/csv",
            key="download_pre_report",
        )
    else:
        st.info("A análise não gerou linhas de resultado. Confira se foram enviados PDFs válidos.")

    # Central de revisão manual: permite visualizar, classificar e anexar PDFs
    # antes da confirmação final. A operação permanece registrada no relatório.
    manual_review.render_manual_review(
        st, analysis, engine, str(st.session_state.get("run_id", "run"))
    )

    candidates_found = 0
    for idx, item in enumerate(analysis.get("items", [])):
        candidates = item.get("aso_candidates", [])
        if not candidates:
            continue
        candidates_found += len(candidates)
        with st.expander(f"ASO encontrado dentro de prontuário — {item.get('employee') or item.get('display_name') or 'colaborador não identificado'}"):
            st.caption("Marque somente as páginas que devem gerar uma cópia independente do ASO. O prontuário completo será preservado.")
            for candidate in candidates:
                key = f"aso_page_{st.session_state.run_id}_{idx}_{candidate.get('page_index', 0)}"
                st.checkbox(
                    f"Separar ASO — página {candidate.get('page_number')} — data {candidate.get('date')} — {candidate.get('attendance_type')}",
                    value=False,
                    key=key,
                )
    if candidates_found:
        st.caption(f"Páginas candidatas a ASO identificadas: {candidates_found}")

    if analysis.get("reason"):
        st.warning(analysis.get("reason"))
    st.warning(
        "A confirmação gera os documentos e os pacotes ZIP. Antes de usar os resultados na rotina oficial, "
        "confira os casos sinalizados e valide o lote com a equipe de Medicina."
    )


def _rows_to_csv(rows: list[dict]) -> bytes:
    import csv
    import io
    buffer = io.StringIO()
    fields = list(dict.fromkeys(key for row in rows for key in row.keys()))
    writer = csv.DictWriter(buffer, fieldnames=fields, delimiter=";", extrasaction="ignore")
    if fields:
        writer.writeheader()
        writer.writerows(rows)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _display_downloads(result: dict, archives: dict) -> None:
    st.success("Processamento concluído e arquivos de saída gerados.")
    cols = st.columns(5)
    cols[0].metric("PDFs analisados", result.get("total", 0))
    cols[1].metric("Itens movimentados", result.get("moved", 0))
    cols[2].metric("Enviados para conferência", result.get("pending_moved", 0))
    cols[3].metric("Falhas de movimentação", result.get("move_errors", 0))
    cols[4].metric("Dossiês com ressalvas", result.get("checklist_warning_groups", 0))
    checklist_alerts = result.get("checklist_alerts", [])
    if checklist_alerts:
        st.warning(
            f"{len(checklist_alerts)} dossiê(s) foram movimentados com ressalvas no checklist. "
            "A movimentação foi permitida, mas esses prontuários NÃO devem ser considerados completos "
            "até a conferência dos exames sinalizados."
        )
        with st.expander("Detalhes dos dossiês movimentados com ressalvas", expanded=True):
            for alert in checklist_alerts:
                st.markdown(
                    f"**{alert.get('employee') or 'Colaborador não identificado'}** — "
                    f"{alert.get('attendance_type') or 'Atendimento não identificado'} — "
                    f"{alert.get('date') or 'Data não identificada'}"
                )
                st.caption(alert.get("checklist_status", "Checklist com ressalvas"))
                if alert.get("missing"):
                    st.write("Exames não localizados: " + str(alert["missing"]))
                if alert.get("uncertain"):
                    st.write("Correspondências inconclusivas: " + str(alert["uncertain"]))
    st.markdown("### Baixar dossiês prontos")
    dossier_archives = archives.get("dossier_archives", [])
    if dossier_archives:
        st.caption("Os ZIPs são divididos em partes para evitar arquivos de download muito grandes. Extraia todas as partes na mesma pasta.")
        for idx, path in enumerate(dossier_archives, start=1):
            try:
                data = safe_read_file(path, max_bytes=180 * 1024 * 1024)
                st.download_button(
                    f"Baixar dossiês — parte {idx}/{len(dossier_archives)} ({path.stat().st_size / 1024 / 1024:.1f} MB)",
                    data=data,
                    file_name=path.name,
                    mime="application/zip",
                    key=f"download_dossier_{st.session_state.run_id}_{idx}",
                )
            except Exception as exc:
                st.error(f"Não foi possível preparar {path.name}: {exc}")
    else:
        st.info("Nenhum documento pronto foi gerado neste processamento.")

    st.markdown("### Pacote de continuidade das pendências")
    st.caption(
        "Guarde este ZIP em local autorizado. Na próxima complementação, envie-o junto com a planilha Benner atualizada "
        "e os novos ASOs. Ele contém os PDFs ainda pendentes e somente os metadados mínimos para evitar releitura." 
    )
    for idx, path in enumerate(archives.get("continuity_archives", []), start=1):
        try:
            data = safe_read_file(path, max_bytes=180 * 1024 * 1024)
            st.download_button(
                f"Baixar continuidade — parte {idx}/{len(archives['continuity_archives'])} ({path.stat().st_size / 1024 / 1024:.1f} MB)",
                data=data,
                file_name=path.name,
                mime="application/zip",
                key=f"download_continuity_{st.session_state.run_id}_{idx}",
            )
        except Exception as exc:
            st.error(f"Não foi possível preparar {path.name}: {exc}")

    report_path = result.get("report")
    if report_path and Path(report_path).exists():
        st.download_button(
            "Baixar relatório final CSV",
            data=Path(report_path).read_bytes(),
            file_name=Path(report_path).name,
            mime="text/csv",
            key=f"download_final_report_{st.session_state.run_id}",
        )
    st.info(
        f"Conteúdo preparado: {archives.get('dossier_files', 0)} arquivos de saída; "
        f"{archives.get('pending_files', 0)} PDFs continuam pendentes; "
        f"{archives.get('unassociated_asos', 0)} ASOs aguardam associação."
    )


def _start_normal_processing(benner_upload, document_uploads) -> None:
    if not benner_upload:
        st.error("Envie a planilha XLSX exportada do Benner.")
        return
    if not document_uploads:
        st.error("Envie os PDFs ou um ZIP contendo os PDFs.")
        return
    if not ENGINE_LOCK.acquire(blocking=False):
        st.error("Outro usuário está executando um processamento. Aguarde e tente novamente.")
        return
    try:
        _check_upload_total([benner_upload, *document_uploads])
        workspace_root = _new_workspace()
        st.session_state.workspace_root = workspace_root
        st.session_state.run_id = uuid.uuid4().hex[:10]
        st.session_state.analysis = None
        st.session_state.final_result = None
        st.session_state.archive_result = None
        workspace = Path(workspace_root)
        _configure_session_workspace()
        with st.spinner("Importando e conferindo a planilha Benner..."):
            benner_stats = _import_benner(benner_upload, workspace)
        st.session_state.last_benner_stats = benner_stats
        staged, warnings = _stage_input_uploads(document_uploads, workspace)
        if not staged:
            st.error("Nenhum PDF foi encontrado nos arquivos enviados.")
            return
        preflight = inspect_pdf_batch(staged)
        st.session_state.preflight = preflight
        if preflight["pages"] > MAX_TOTAL_PAGES:
            st.error(
                f"O lote possui {preflight['pages']:,} páginas. O limite operacional inicial é {MAX_TOTAL_PAGES:,}. "
                "Divida o conjunto em lotes menores."
            )
            return
        if warnings:
            with st.expander("Avisos da extração do ZIP"):
                for warning in warnings:
                    st.write(warning)
        st.markdown("#### Pré-validação")
        a, b, c, d = st.columns(4)
        a.metric("PDFs", preflight["files"])
        b.metric("Páginas", preflight["pages"])
        c.metric("Tamanho total", f"{preflight['bytes'] / 1024 / 1024:.1f} MB")
        d.metric("Erros estruturais", len(preflight["invalid"]) + len(preflight["encrypted"]))
        if preflight["invalid"]:
            st.warning(f"{len(preflight['invalid'])} PDF(s) não abriram ou não têm páginas. Serão mantidos para registro de conferência.")
        if preflight["encrypted"]:
            st.warning(f"{len(preflight['encrypted'])} PDF(s) estão protegidos por senha e devem ir para conferência.")

        progress = st.progress(0.0)
        status = st.empty()
        callback = _progress_callback(progress, status, {"time": 0.0})
        with st.spinner("Analisando documentos com as regras da versão 1.27..."):
            _configure_session_workspace()
            analysis = engine.analyze_pdfs(progress_callback=callback)
        st.session_state.analysis = analysis
        st.session_state.analysis_mode = "PROCESSAMENTO_NORMAL"
        st.session_state.active_upload_warnings = warnings
        status.caption("Análise concluída. Confira o resultado abaixo antes de confirmar.")
        progress.progress(0.65)
    except Exception as exc:
        st.error(f"Não foi possível iniciar o processamento: {exc}")
    finally:
        ENGINE_LOCK.release()


def _start_complement(benner_upload, continuity_upload, aso_uploads) -> None:
    if not benner_upload:
        st.error("Envie a planilha XLSX atualizada do Benner.")
        return
    if not continuity_upload:
        st.error("Envie todas as partes ZIP de continuidade geradas pelo Organizador Medicina Web.")
        return
    if not aso_uploads:
        st.error("Envie os novos ASOs que chegaram depois dos exames.")
        return
    if not ENGINE_LOCK.acquire(blocking=False):
        st.error("Outro usuário está executando um processamento. Aguarde e tente novamente.")
        return
    try:
        _check_upload_total([benner_upload, *continuity_upload, *aso_uploads])
        workspace_root = _new_workspace()
        st.session_state.workspace_root = workspace_root
        st.session_state.run_id = uuid.uuid4().hex[:10]
        st.session_state.analysis = None
        st.session_state.final_result = None
        st.session_state.archive_result = None
        workspace = Path(workspace_root)
        _configure_session_workspace()
        benner_stats = _import_benner(benner_upload, workspace)
        pending_paths, archived_asos, warnings = load_continuity_archive(continuity_upload, workspace)
        selected_asos, stage_warnings = _stage_input_uploads(aso_uploads, workspace)
        selected_asos = list(dict.fromkeys(archived_asos + selected_asos))
        if not pending_paths:
            st.warning("O pacote de continuidade não contém PDFs em PENDENTES_CONFERENCIA.")
        if not selected_asos:
            st.error("Nenhum ASO foi encontrado para complementar as pendências.")
            return
        preflight = inspect_pdf_batch(pending_paths + selected_asos)
        if preflight["pages"] > MAX_TOTAL_PAGES:
            st.error(f"O conjunto tem {preflight['pages']:,} páginas; limite inicial: {MAX_TOTAL_PAGES:,}.")
            return
        progress = st.progress(0.0)
        status = st.empty()
        callback = _progress_callback(progress, status, {"time": 0.0})
        with st.spinner("Comparando os novos ASOs com os metadados das pendências..."):
            _configure_session_workspace()
            aso_paths = sorted(p.resolve() for p in engine.ENTRY_DIR.glob("*.pdf"))
            analysis = engine.analyze_pending_complement(aso_paths, progress_callback=callback)
        st.session_state.analysis = analysis
        st.session_state.analysis_mode = "COMPLEMENTACAO_ASO"
        st.session_state.last_benner_stats = benner_stats
        st.session_state.active_upload_warnings = warnings + stage_warnings
        st.session_state.preflight = preflight
        progress.progress(0.65)
        status.caption("Comparação concluída. Confira as associações antes de confirmar.")
    except Exception as exc:
        st.error(f"Não foi possível complementar as pendências: {exc}")
    finally:
        ENGINE_LOCK.release()


# Header
st.markdown(f'<div class="main-title">🩺 Organizador Medicina Web {engine.ENGINE_VERSION}</div>', unsafe_allow_html=True)
st.markdown('<div class="subtle">Processamento documental, associação de ASOs e montagem de dossiês ocupacionais.</div>', unsafe_allow_html=True)
st.write("")
st.markdown(
    '<div class="security-note"><b>Documentos confidenciais:</b> os arquivos enviados são processados no ambiente de hospedagem. '
    'Mantenha esta aplicação privada, restrinja o acesso aos usuários autorizados e não publique documentos ou bases no GitHub. '
    'Baixe os resultados e o pacote de continuidade antes de encerrar a sessão.</div>',
    unsafe_allow_html=True,
)

with st.sidebar:
    st.header("Operação")
    mode = st.radio(
        "Selecione o processamento",
        ["Novo lote de documentos", "Complementar pendências com ASOs"],
        key="operation_mode",
    )
    st.divider()
    st.caption("Motor documental baseado nas regras do Organizador Medicina desktop v1.27.")
    st.caption("Processamentos são serializados neste protótipo para evitar conflitos no OCR e no banco SQLite.")
    if st.button("Limpar sessão e arquivos temporários", use_container_width=True):
        _reset_session()
        st.rerun()

if mode == "Novo lote de documentos":
    st.subheader("1. Enviar documentos")
    col1, col2 = st.columns([1, 1])
    with col1:
        benner_upload = st.file_uploader(
            "Planilha Benner (.xlsx)", type=["xlsx"], key="benner_normal",
            help="Use a exportação atual do Benner, contendo CPF e nome dos colaboradores.",
        )
    with col2:
        document_uploads = st.file_uploader(
            "PDFs ou ZIP com PDFs", type=["pdf", "zip"], accept_multiple_files=True,
            key="docs_normal", help="Para muitos documentos, prefira reunir os PDFs em um ZIP."
        )
    st.caption(
        f"Limites operacionais iniciais: até {MAX_PDF_FILES:,} PDFs, {MAX_TOTAL_PAGES:,} páginas "
        f"e {MAX_TOTAL_UPLOAD_BYTES / 1024 / 1024:.0f} MB enviados por execução. São limites de segurança do protótipo, não garantia de desempenho."
    )
    if st.button("ANALISAR DOCUMENTOS", type="primary", use_container_width=True, key="start_normal"):
        _start_normal_processing(benner_upload, document_uploads)
else:
    st.subheader("1. Complementar atendimentos que ficaram sem ASO")
    col1, col2 = st.columns(2)
    with col1:
        benner_upload = st.file_uploader("Planilha Benner atualizada (.xlsx)", type=["xlsx"], key="benner_complement")
        continuity_upload = st.file_uploader(
            "Pacote(s) de continuidade anterior (.zip)", type=["zip"], accept_multiple_files=True, key="continuity_zip",
            help="Envie todas as partes CONTINUIDADE_PENDENCIAS baixadas na execução anterior."
        )
    with col2:
        aso_uploads = st.file_uploader(
            "Novos ASOs (.pdf ou ZIP somente com ASOs)", type=["pdf", "zip"], accept_multiple_files=True,
            key="aso_complement", help="Inclua ASOs recém-chegados e, se necessário, ASOs não associados do pacote anterior."
        )
    if st.button("COMPLEMENTAR PENDÊNCIAS COM ASOs", type="primary", use_container_width=True, key="start_complement"):
        _start_complement(benner_upload, continuity_upload, aso_uploads)

# Persist the analysis in session state between the review and confirmation reruns.
analysis = st.session_state.get("analysis")
if analysis is not None:
    st.divider()
    _display_review(analysis)
    st.markdown("### 2. Confirmar e gerar os arquivos")
    confirm_label = "CONFIRMAR ASSOCIAÇÕES E GERAR ZIP" if analysis.get("complement_mode") else "CONFIRMAR E GERAR DOSSIÊS ZIP"
    if st.button(confirm_label, type="primary", use_container_width=True, key=f"confirm_{st.session_state.run_id}", disabled=bool(st.session_state.get("final_result"))):
        date_approvals = {}
        for item_index, item in enumerate(analysis.get("items", [])):
            candidates = item.get("date_review_candidates", [])
            if candidates:
                date_approvals[item_index] = all(
                    bool(st.session_state.get(_date_review_widget_key(str(st.session_state.run_id), item_index, candidate_index), False))
                    for candidate_index in range(len(candidates))
                )
        engine.apply_date_review_approvals(analysis, date_approvals)
        for idx, item in enumerate(analysis.get("items", [])):
            chosen = []
            for candidate in item.get("aso_candidates", []):
                key = f"aso_page_{st.session_state.run_id}_{idx}_{candidate.get('page_index', 0)}"
                if st.session_state.get(key, False):
                    chosen.append(candidate)
            item["extract_aso_pages"] = chosen
        progress = st.progress(0.65)
        status = st.empty()
        callback = _progress_callback(progress, status, {"time": 0.0})
        try:
            with st.spinner("Validando os PDFs, montando prontuários e preparando os ZIPs..."):
                result, archives = _confirm_and_generate(callback)
            st.session_state.final_result = result
            st.session_state.archive_result = archives
            st.success("Arquivos gerados. Baixe todas as partes e o pacote de continuidade abaixo.")
        except Exception as exc:
            st.error(f"A montagem dos dossiês falhou. Os arquivos que ainda não foram publicados permanecem no espaço temporário da sessão. Detalhe: {exc}")
    if st.session_state.get("final_result") and st.session_state.get("archive_result"):
        st.divider()
        _display_downloads(st.session_state.final_result, st.session_state.archive_result)

st.divider()
st.caption(
    "Versão Web em validação. A classificação e as regras de associação foram transportadas do código desktop 1.27; "
    "a interface, o armazenamento de sessão e a entrega em ZIP foram adaptados para navegador. "
    "Valide sempre os resultados antes de utilizar os arquivos em dossiês oficiais."
)
