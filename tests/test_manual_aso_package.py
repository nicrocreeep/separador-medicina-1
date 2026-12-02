from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    import pymupdf as fitz
except Exception:
    import fitz

from modules import engine as core_engine
from modules.manual_review import create_manual_package, _date_outside_aso_window


class ManualASOPackageTests(unittest.TestCase):
    def _make_pdf(self, path: Path, content: str) -> Path:
        document = fitz.open()
        page = document.new_page()
        page.insert_text((60, 80), content)
        document.save(path)
        document.close()
        return path

    def _fake_engine(self, root: Path):
        entry = root / "ENTRADAS"
        pending = root / "PENDENTES"
        dossier = root / "DOSSIER"
        entry.mkdir()
        pending.mkdir()
        dossier.mkdir()
        return SimpleNamespace(
            ENTRY_DIR=entry,
            PENDING_DIR=pending,
            DOSSIER_DIR=dossier,
            fitz=fitz,
            parse_date_tokens=core_engine.parse_date_tokens,
            get_collaborator=lambda cpf: ("COLABORADOR TESTE",),
            get_or_create_local_person=lambda *args: ("COLABORADOR TESTE", "COLABORADOR TESTE"),
            resolve_existing_dossier_folder=lambda *args: ("COLABORADOR TESTE", "pasta confirmada"),
            file_sha256=core_engine.file_sha256,
            compare_aso_exam_checklist=lambda details, docs: {
                "state": "sem_lista",
                "requested": [],
                "found": [],
                "missing": [],
                "uncertain": [],
                "summary": "Lista do ASO não disponível no teste.",
            },
            safe_filename=core_engine.safe_filename,
            attendance_folder_path=lambda employee_root, attendance, date: (
                employee_root / attendance / date
            ),
            mask_cpf=lambda cpf: "***.***.***-**",
            _signed_date_difference_days=core_engine._signed_date_difference_days,
            ASO_EXAM_DATE_WINDOW_DAYS=3,
        )

    def test_manually_builds_package_from_unrecognized_aso_and_ready_individual_pdf(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = self._fake_engine(root)
            aso = self._make_pdf(engine.ENTRY_DIR / "aso.pdf", "ASO - COLABORADOR TESTE")
            exam = self._make_pdf(engine.ENTRY_DIR / "hemograma.pdf", "HEMOGRAMA - COLABORADOR TESTE")

            analysis = {
                "items": [
                    {
                        "source": str(aso),
                        "ready": False,
                        "manual_is_aso": True,
                        "manual_name": "",
                        "manual_requested_exam_details": {
                            "available": False,
                            "reliable": False,
                            "state": "sem_lista",
                            "keys": set(),
                            "labels": [],
                            "unmapped": [],
                        },
                        "row_index": 0,
                    },
                    {
                        "source": str(exam),
                        "ready": True,
                        "manual_is_aso": False,
                        "manual_exam_keys": {"HEMOGRAMA"},
                        "manual_checklist_exam_keys": {"HEMOGRAMA"},
                        "manual_clinical_form": False,
                        "manual_visual_radiography_candidate": False,
                        "row_index": 1,
                    },
                ],
                "results": [
                    {"Arquivo original": "aso.pdf", "Resultado": "CONFERIR - identidade não confirmada"},
                    {"Arquivo original": "hemograma.pdf", "Resultado": "PRONTO PARA MOVIMENTAR"},
                ],
            }

            package_index = create_manual_package(
                analysis=analysis,
                aso_index=0,
                exam_document_indices=[1],
                employee_cpf="12345678901",
                attendance_type="DEMISSIONAL",
                aso_date="09/10/2026",
                confirmed=True,
                engine=engine,
            )

            self.assertEqual(package_index, 2)
            package = analysis["items"][package_index]
            self.assertTrue(package["ready"])
            self.assertTrue(package["is_upseg_group"])
            self.assertEqual(package["date"], "09.10.2026")
            self.assertEqual(package["source_files"], [str(aso.resolve()), str(exam.resolve())])
            self.assertEqual(package["exam_sources"], [str(exam.resolve())])
            self.assertEqual(analysis["items"][0]["manual_attached_to"], package_index)
            self.assertEqual(analysis["items"][1]["manual_attached_to"], package_index)
            self.assertEqual(analysis["results"][0]["Resultado"], "INCLUÍDO EM PACOTE MONTADO MANUALMENTE — COLABORADOR TESTE")
            self.assertEqual(analysis["results"][1]["Resultado"], "INCLUÍDO EM PACOTE MONTADO MANUALMENTE — COLABORADOR TESTE")


    def test_manual_package_outside_three_day_window_requires_explicit_override(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = self._fake_engine(root)
            aso = self._make_pdf(engine.ENTRY_DIR / "aso.pdf", "ASO - COLABORADOR TESTE")
            exam = self._make_pdf(engine.ENTRY_DIR / "hemograma.pdf", "HEMOGRAMA - COLABORADOR TESTE")
            analysis = {
                "items": [
                    {
                        "source": str(aso), "ready": False, "manual_is_aso": True,
                        "manual_requested_exam_details": {"available": False, "reliable": False,
                            "state": "sem_lista", "keys": set(), "labels": [], "unmapped": []},
                        "row_index": 0,
                    },
                    {
                        "source": str(exam), "ready": True, "manual_is_aso": False,
                        "manual_date": "16.10.2026",
                        "manual_exam_keys": {"HEMOGRAMA"},
                        "manual_checklist_exam_keys": {"HEMOGRAMA"},
                        "manual_clinical_form": False,
                        "manual_visual_radiography_candidate": False,
                        "row_index": 1,
                    },
                ],
                "results": [{}, {}],
            }

            with self.assertRaisesRegex(ValueError, "7 dia"):
                create_manual_package(
                    analysis, 0, [1], "12345678901",
                    "DEMISSIONAL", "09/10/2026", True, engine
                )

            package_index = create_manual_package(
                analysis, 0, [1], "12345678901",
                "DEMISSIONAL", "09/10/2026", True, engine,
                confirm_outside_window=True,
            )
            package = analysis["items"][package_index]
            package_row = analysis["results"][package["row_index"]]
            self.assertEqual(package["manual_date_window_exceptions"][0]["delta_days"], 7)
            self.assertIn("hemograma.pdf", package_row["Documentos associados fora da janela de 3 dias"])
            self.assertIn("EXCEÇÃO DE DATA CONFIRMADA", package_row["Status da associação por data"])

    def test_manual_date_window_accepts_three_days_and_rejects_four(self):
        engine = self._fake_engine(Path(tempfile.mkdtemp()))
        self.assertIsNone(_date_outside_aso_window("12.10.2026", "09.10.2026", engine))
        self.assertEqual(_date_outside_aso_window("13.10.2026", "09.10.2026", engine), 4)

    def test_manual_package_requires_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = self._fake_engine(root)
            aso = self._make_pdf(engine.ENTRY_DIR / "aso.pdf", "ASO")
            exam = self._make_pdf(engine.ENTRY_DIR / "exam.pdf", "EXAME")
            analysis = {
                "items": [
                    {"source": str(aso), "ready": False, "manual_is_aso": True, "row_index": 0},
                    {"source": str(exam), "ready": False, "manual_is_aso": False, "row_index": 1},
                ],
                "results": [{}, {}],
            }
            with self.assertRaisesRegex(ValueError, "Confirme que conferiu"):
                create_manual_package(
                    analysis, 0, [1], "12345678901", "DEMISSIONAL",
                    "09/10/2026", False, engine
                )


if __name__ == "__main__":
    unittest.main()
