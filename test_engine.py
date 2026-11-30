from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules import engine
from modules.web_utils import extract_document_zip, export_pending_index


def make_pdf(path: Path, text: str = "Documento de teste") -> Path:
    with engine.fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 70), text, fontsize=11)
        doc.save(path)
    return path


def make_benner_xlsx(path: Path) -> Path:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["CPF", "MATRICULA", "FUNCIONARIO", "CARGO ATUAL", "DATA ADMISSAO", "DATA DEMISSAO"])
    sheet.append(["52998224725", "MAT-001", "MARIA TESTE", "AUXILIAR", "2024-01-01", ""])
    workbook.save(path)
    return path


class FakeUpload:
    def __init__(self, name: str, data: bytes):
        self.name = name
        self._buffer = data
        self.size = len(data)

    def getbuffer(self):
        return memoryview(self._buffer)


class FakeOCR:
    def __call__(self, image):
        return SimpleNamespace(txts=[])


def test_cpf_and_classification_rules():
    assert engine.valid_cpf("529.982.247-25")
    assert not engine.valid_cpf("111.111.111-11")
    assert engine.page_is_clinical_form("ESTILO DE VIDA E ANTECEDENTES")
    assert engine.page_is_aso("ATESTADO DE SAUDE OCUPACIONAL APTO")
    kind, reason, exam_keys, aso_pages, clinical = engine.classify_pages(
        "",
        ["ATESTADO DE SAUDE OCUPACIONAL\nRISCOS OCUPACIONAIS\nAPTO\nADMISSIONAL"],
    )
    assert kind == "ASO"
    assert aso_pages == 1


def test_zip_extraction_ignores_path_traversal(tmp_path):
    archive_io = io.BytesIO()
    with zipfile.ZipFile(archive_io, "w") as zf:
        zf.writestr("documentos/laudo.pdf", b"not a real pdf")
        zf.writestr("../escape.pdf", b"malicious")
    upload = FakeUpload("lote.zip", archive_io.getvalue())
    staged, skipped = extract_document_zip(upload, tmp_path / "entrada")
    assert len(staged) == 1
    assert staged[0].name == "laudo.pdf"
    assert skipped and "inseguro" in skipped[0].lower()
    assert not (tmp_path / "escape.pdf").exists()


def test_benner_import_and_simple_aso_movement(tmp_path):
    workspace = tmp_path / "workspace"
    engine.configure_workspace(workspace)
    xlsx = make_benner_xlsx(tmp_path / "benner.xlsx")
    stats = engine.import_benner_xlsx(xlsx)
    assert stats["people"] == 1
    assert "52998224725" in engine.get_known_cpf_set()

    aso_path = engine.ENTRY_DIR / "aso_maria.pdf"
    make_pdf(
        aso_path,
        "ATESTADO DE SAUDE OCUPACIONAL\n"
        "Nome: MARIA TESTE\nCPF: 52998224725\n"
        "RISCOS OCUPACIONAIS\nAPTO\nADMISSIONAL\n"
        "DATA DO EXAME: 01/03/2026",
    )
    engine._ocr_engine = FakeOCR()
    engine._ocr_error = None
    analysis = engine.analyze_pdfs()
    assert analysis["total"] == 1
    assert len(analysis["items"]) == 1
    assert analysis["items"][0]["ready"] is True
    result = engine.execute_movement_plan(analysis)
    assert result["move_errors"] == 0
    assert result["moved"] == 1
    output_files = list(engine.DOSSIER_DIR.rglob("*.pdf"))
    assert len(output_files) == 1
    assert output_files[0].name.startswith("ASO - MARIA TESTE")


def test_pending_index_export_is_json(tmp_path):
    engine.configure_workspace(tmp_path / "workspace-index")
    pending = engine.PENDING_DIR / "pending.pdf"
    make_pdf(pending, "Laudo de teste")
    sha = engine.file_sha256(pending)
    with engine.db_connect() as con:
        con.execute(
            "INSERT INTO pending_document_index(sha256,original_name,metadata_json,indexed_at) VALUES(?,?,?,?)",
            (sha, pending.name, json.dumps({"schema_version": engine.PENDING_INDEX_SCHEMA_VERSION, "name": "TESTE", "birth_date": "14.02.1984", "page_count": 1}), "2026-11-27"),
        )
        con.commit()
    records = json.loads(export_pending_index().decode("utf-8"))
    assert len(records) == 1
    assert records[0]["sha256"] == sha


def test_continuity_archive_round_trip(tmp_path):
    from modules.web_utils import build_output_archives, load_continuity_archive

    first_root = tmp_path / "first"
    engine.configure_workspace(first_root)
    pending_path = engine.PENDING_DIR / "laudo_pendente.pdf"
    make_pdf(pending_path, "UPSEG LAUDO TESTE")
    aso_path = engine.ENTRY_DIR / "aso_nao_associado.pdf"
    make_pdf(aso_path, "ASO PARA NOVA TENTATIVA")
    sha = engine.file_sha256(pending_path)
    with engine.db_connect() as con:
        con.execute(
            "INSERT INTO pending_document_index(sha256,original_name,metadata_json,indexed_at) VALUES(?,?,?,?)",
            (sha, pending_path.name, json.dumps({"schema_version": engine.PENDING_INDEX_SCHEMA_VERSION, "name": "MARIA TESTE", "birth_date": "14.02.1984", "page_count": 1}), "2026-11-27"),
        )
        con.commit()
    archives = build_output_archives(first_root, "TESTE")
    assert archives["continuity_archives"]
    continuity_path = archives["continuity_archives"][0]
    uploaded = FakeUpload(continuity_path.name, continuity_path.read_bytes())

    second_root = tmp_path / "second"
    engine.configure_workspace(second_root)
    restored_pending, restored_asos, warnings = load_continuity_archive(uploaded, second_root)
    assert len(restored_pending) == 1
    assert len(restored_asos) == 1
    assert not warnings
    cached, reused, missing = engine.load_pending_document_index(restored_pending)
    assert reused == 1
    assert missing == 0


def test_upseg_group_creates_merged_prontuario_and_separate_aso(tmp_path):
    workspace = tmp_path / "upseg-workspace"
    engine.configure_workspace(workspace)
    xlsx = make_benner_xlsx(tmp_path / "benner-upseg.xlsx")
    engine.import_benner_xlsx(xlsx)

    make_pdf(
        engine.ENTRY_DIR / "aso.pdf",
        "ATESTADO DE SAUDE OCUPACIONAL\n"
        "Nome: MARIA TESTE\nCPF: 52998224725\n"
        "ADMISSIONAL\nRISCOS OCUPACIONAIS\nAPTO\n"
        "DATA DO EXAME: 01/03/2026\n"
        "EXAMES COMPLEMENTARES\n(X) ELETROCARDIOGRAMA\n( ) RADIOGRAFIA",
    )
    make_pdf(
        engine.ENTRY_DIR / "ecg.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo Médico - ELETROCARDIOGRAMA\n"
        "Nome: MARIA TESTE\nCPF: 52998224725\nIndicação: ADMISSIONAL\n"
        "Data do exame: 01/03/2026\nConclusão: Normal",
    )
    make_pdf(
        engine.ENTRY_DIR / "audiometria.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo Médico - AUDIOMETRIA\n"
        "Nome: MARIA TESTE\nCPF: 52998224725\nIndicação: ADMISSIONAL\n"
        "Data do exame: 01/03/2026\nConclusão: Normal",
    )
    engine._ocr_engine = FakeOCR()
    engine._ocr_error = None
    analysis = engine.analyze_pdfs()
    assert analysis["upseg_group_count"] == 1
    assert analysis["ready"] == 1
    assert analysis["results"][0]["Status da conferência de exames"].startswith("COMPLETO")

    movement = engine.execute_movement_plan(analysis)
    assert movement["clinic_groups_created"] == 1
    files = sorted(engine.DOSSIER_DIR.rglob("*.pdf"))
    assert len(files) == 2
    names = [p.name for p in files]
    assert any(name.startswith("PRONTUARIO - MARIA TESTE") for name in names)
    assert any(name.startswith("ASO - MARIA TESTE") for name in names)
    prontuario = next(p for p in files if p.name.startswith("PRONTUARIO"))
    with engine.fitz.open(prontuario) as doc:
        assert len(doc) == 2

    # O ZIP final precisa conter o nome do colaborador diretamente na raiz,
    # para que seja extraído dentro da pasta oficial sem uma subpasta duplicada.
    from modules.web_utils import build_output_archives
    archives = build_output_archives(workspace, operation="TESTE_UPSEG")
    dossier_zip = archives["dossier_archives"][0]
    with zipfile.ZipFile(dossier_zip) as zf:
        names = zf.namelist()
        assert any(name.startswith("MARIA TESTE/") and "PRONTUARIO" in name for name in names)
        assert not any(name.startswith("DOSSIÊ_COLABORADORES/") for name in names)


def test_one_day_exam_date_difference_requires_manual_review(tmp_path):
    workspace = tmp_path / "one-day-date-review"
    engine.configure_workspace(workspace)

    make_pdf(
        engine.ENTRY_DIR / "aso_maria.pdf",
        "ATESTADO DE SAUDE OCUPACIONAL\n"
        "Nome: MARIA TESTE\nCPF: 52998224725\n"
        "RISCOS OCUPACIONAIS\nAPTO\nADMISSIONAL\n"
        "DATA DO EXAME: 03/03/2026\n"
        "EXAMES COMPLEMENTARES\n(X) ELETROCARDIOGRAMA\n(X) ESPIROMETRIA",
    )
    make_pdf(
        engine.ENTRY_DIR / "ecg_maria.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo Médico - ELETROCARDIOGRAMA\n"
        "Nome: MARIA TESTE\nData de Nascimento: 14/02/1984\n"
        "Indicação: ADMISSIONAL\nData do Exame: 03/03/2026\nConclusão: Normal",
    )
    make_pdf(
        engine.ENTRY_DIR / "espirometria_maria.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo de Espirometria\n"
        "Nome: MARIA TESTE\nData de Nascimento: 14/02/1984\n"
        "Indicação: ADMISSIONAL\nData do exame: 04/03/2026\n"
        "Conclusão: exame de função pulmonar",
    )
    engine._ocr_engine = FakeOCR()
    engine._ocr_error = None

    analysis = engine.analyze_pdfs()
    assert analysis["upseg_pending_count"] == 1
    assert analysis["upseg_group_count"] == 0
    item = next(item for item in analysis["items"] if item.get("is_upseg_group"))
    assert item["date_review_required"] is True
    assert item["ready"] is False
    assert len(item["date_review_candidates"]) == 1
    candidate = item["date_review_candidates"][0]
    assert candidate["exam_date"] == "04.03.2026"
    assert candidate["aso_date"] == "03.03.2026"
    assert candidate["delta_days"] == 1
    assert candidate["birth_date_confirmed"] is True
    assert "ESPIROMETRIA" in candidate["exam_keys"]

    # A aprovação precisa ser explícita; antes dela, o pacote permanece pendente.
    engine.apply_date_review_approvals(analysis, {0: False})
    assert item["ready"] is False
    assert analysis["upseg_pending_count"] == 1

    engine.apply_date_review_approvals(analysis, {0: True})
    assert item["ready"] is True
    assert analysis["upseg_group_count"] == 1
    assert "manualmente" in analysis["results"][item["row_index"]]["Resultado"].lower()

    movement = engine.execute_movement_plan(analysis)
    assert movement["clinic_groups_created"] == 1
    output_pdfs = sorted(engine.DOSSIER_DIR.rglob("*.pdf"))
    assert len(output_pdfs) == 2
    assert any(path.name.startswith("PRONTUARIO - MARIA TESTE") for path in output_pdfs)
    assert any(path.name.startswith("ASO - MARIA TESTE") for path in output_pdfs)
    merged = next(path for path in output_pdfs if path.name.startswith("PRONTUARIO"))
    with engine.fitz.open(merged) as doc:
        assert len(doc) == 2


def test_one_day_date_difference_without_birthdate_or_matching_cpf_is_not_auto_candidate(tmp_path):
    workspace = tmp_path / "one-day-date-no-identity"
    engine.configure_workspace(workspace)
    make_pdf(
        engine.ENTRY_DIR / "aso_maria.pdf",
        "ATESTADO DE SAUDE OCUPACIONAL\nNome: MARIA TESTE\nCPF: 52998224725\n"
        "RISCOS OCUPACIONAIS\nAPTO\nADMISSIONAL\nDATA DO EXAME: 03/03/2026\n"
        "EXAMES COMPLEMENTARES\n(X) ESPIROMETRIA",
    )
    make_pdf(
        engine.ENTRY_DIR / "espirometria_sem_nascimento.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo de Espirometria\n"
        "Nome: MARIA TESTE\nIndicação: ADMISSIONAL\nData do exame: 04/03/2026\n"
        "Conclusão: exame de função pulmonar",
    )
    engine._ocr_engine = FakeOCR()
    engine._ocr_error = None
    analysis = engine.analyze_pdfs()
    assert not any(item.get("date_review_candidates") for item in analysis["items"])



def test_one_day_review_uses_matching_cpf_in_supporting_prontuario_without_attendance_label(tmp_path):
    workspace = tmp_path / "one-day-date-review-alex-pattern"
    engine.configure_workspace(workspace)
    make_pdf(
        engine.ENTRY_DIR / "aso.pdf",
        "ATESTADO DE SAUDE OCUPACIONAL\nNome: ALEX SANDRO LIMA ANUCIACAO\n"
        "CPF: 01652439536\nRISCOS OCUPACIONAIS\nAPTO\nADMISSIONAL\n"
        "DATA DO EXAME: 03/03/2026\nEXAMES COMPLEMENTARES\n(X) ESPIROMETRIA",
    )
    # Prontuário de apoio: confirma a pessoa por CPF, nome, nascimento e data,
    # mas não tem um único tipo de atendimento extraível no conjunto das páginas.
    make_pdf(
        engine.ENTRY_DIR / "prontuario.pdf",
        "UPSEG MEDICINA DO TRABALHO\nPRONTUARIO CLINICO\n"
        "Nome: ALEX SANDRO LIMA ANUCIACAO\nCPF: 01652439536\n"
        "Data de Nascimento: 14/02/1984\nData do exame: 03/03/2026\n"
        "ESTILO DE VIDA E ANTECEDENTES",
    )
    make_pdf(
        engine.ENTRY_DIR / "espirometria.pdf",
        "UPSEG MEDICINA DO TRABALHO\nLaudo de Espirometria\n"
        "Nome: ALEX SANDRO LIMA ANUCIACAO\nData de Nascimento: 14/02/1984\n"
        "Indicação: ADMISSIONAL\nData do exame: 04/03/2026\n"
        "Conclusão: exame de função pulmonar",
    )
    engine._ocr_engine = FakeOCR()
    engine._ocr_error = None

    analysis = engine.analyze_pdfs()
    item = next(item for item in analysis["items"] if item.get("is_upseg_group"))
    assert item["date_review_required"] is True
    assert item["ready"] is False
    assert len(item["date_review_candidates"]) == 1
    candidate = item["date_review_candidates"][0]
    assert candidate["exam_date"] == "04.03.2026"
    assert candidate["aso_date"] == "03.03.2026"
    assert candidate["birth_date_confirmed"] is True
    assert "CPF" in candidate["identity_basis"] or "cpf" in candidate["identity_basis"].lower()

    # Nunca é aprovada automaticamente: depende da confirmação humana.
    engine.apply_date_review_approvals(analysis, {0: False})
    assert item["ready"] is False
    engine.apply_date_review_approvals(analysis, {0: True})
    assert item["ready"] is True
