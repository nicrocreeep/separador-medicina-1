from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from modules.manual_review import (
    _safe_package_target,
    attach_pending_pdf,
    confirm_blocked_package,
    exclude_document,
    exclude_package,
    unresolved_count,
    _quantity_blocked,
)


class ManualReviewSafetyTests(unittest.TestCase):
    def _package(self, ready: bool = True):
        return {
            "is_upseg_group": True,
            "aso_source": "/tmp/aso.pdf",
            "employee": "COLABORADOR TESTE",
            "folder_name": "COLABORADOR TESTE",
            "date": "14.01.2026",
            "attendance_type": "DEMISSIONAL",
            "ready": ready,
            "exam_sources": ["/tmp/hemograma.pdf"],
            "source_files": ["/tmp/aso.pdf", "/tmp/hemograma.pdf"],
            "row_index": 0,
        }

    def test_ready_confirmed_package_is_valid_target(self):
        self.assertTrue(_safe_package_target(self._package(), {}))

    def test_pending_date_review_blocks_manual_attachment(self):
        item = self._package()
        item["date_review_required"] = True
        item["date_review_approved"] = False
        self.assertFalse(_safe_package_target(item, {}))

    def test_missing_identity_blocks_manual_attachment(self):
        item = self._package()
        item["employee"] = ""
        self.assertFalse(_safe_package_target(item, {}))

    def test_quantity_blocked_package_can_be_released_manually(self):
        item = self._package(ready=False)
        row = {"Resultado": "CONFERIR - Não há quantidade suficiente de laudos distintos para montar o prontuário"}
        analysis = {"items": [item], "results": [row]}

        self.assertEqual(unresolved_count(analysis), 1)
        confirm_blocked_package(analysis, 0, confirmed=True)

        self.assertTrue(item["ready"])
        self.assertTrue(item["manual_package_approved"])
        self.assertEqual(unresolved_count(analysis), 0)
        self.assertIn("CONFERIDO MANUALMENTE", row["Resultado"])

    def test_manual_release_does_not_override_identity_or_date_block(self):
        item = self._package(ready=False)
        item["date_review_required"] = True
        row = {"Resultado": "CONFERIR - Não há quantidade suficiente de laudos distintos"}
        analysis = {"items": [item], "results": [row]}
        with self.assertRaises(ValueError):
            confirm_blocked_package(analysis, 0, confirmed=True)
        self.assertFalse(item["ready"])

    def test_excluding_a_blocked_package_resolves_central_without_deleting_local_original(self):
        item = self._package(ready=False)
        row = {"Arquivo original": "Pacote clínico"}
        analysis = {"items": [item], "results": [row]}
        exclude_package(analysis, 0)
        self.assertTrue(item["manual_excluded"])
        self.assertEqual(unresolved_count(analysis), 0)
        self.assertIn("EXCLUÍDO MANUALMENTE", row["Resultado"])

    def test_excluding_standalone_document_only_marks_upload_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = root / "ENTRADAS"
            pending = root / "PENDENTES"
            entry.mkdir()
            pending.mkdir()
            pdf = entry / "arquivo.pdf"
            pdf.write_bytes(b"%PDF-test")
            engine = SimpleNamespace(ENTRY_DIR=entry, PENDING_DIR=pending)
            item = {"source": str(pdf), "row_index": 0, "ready": False}
            row = {"Arquivo original": "arquivo.pdf"}
            analysis = {"items": [item], "results": [row]}

            exclude_document(analysis, 0, engine)

            self.assertTrue(item["manual_excluded"])
            self.assertTrue(pdf.exists(), "A cópia não deve ser apagada antes da confirmação final.")
            self.assertEqual(unresolved_count(analysis), 0)
            self.assertIn("EXCLUÍDO MANUALMENTE", row["Resultado"])

    def test_attaching_document_to_confirmed_package_needs_no_extra_checkbox(self):
        import hashlib

        class FakePdf:
            is_encrypted = False

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def __len__(self):
                return 1

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = root / "ENTRADAS"
            pending = root / "PENDENTES"
            entry.mkdir()
            pending.mkdir()
            aso = entry / "aso.pdf"
            exam = entry / "laudo.pdf"
            aso.write_bytes(b"%PDF-aso")
            exam.write_bytes(b"%PDF-laudo")
            engine = SimpleNamespace(
                ENTRY_DIR=entry,
                PENDING_DIR=pending,
                fitz=SimpleNamespace(open=lambda _path: FakePdf()),
                file_sha256=lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                ASO_EXAM_DATE_WINDOW_DAYS=3,
                _signed_date_difference_days=lambda _document_date, _aso_date: 0,
            )
            source_item = {"source": str(exam), "date": "14.01.2026", "row_index": 0, "ready": False}
            target_item = {
                "is_upseg_group": True,
                "aso_source": str(aso),
                "employee": "COLABORADOR TESTE",
                "folder_name": "COLABORADOR TESTE",
                "date": "14.01.2026",
                "attendance_type": "PERIÓDICO",
                "ready": True,
                "exam_sources": [str(aso)],
                "source_files": [str(aso)],
                "source_count": 1,
                "unique_pages": 1,
                "row_index": 1,
            }
            analysis = {
                "items": [source_item, target_item],
                "results": [{"Arquivo original": "laudo.pdf"}, {"Arquivo original": "aso.pdf"}],
            }

            attach_pending_pdf(analysis, 0, 1, engine)

            self.assertEqual(source_item["manual_attached_to"], 1)
            self.assertIn(str(exam.resolve()), target_item["source_files"])
            self.assertEqual(target_item["source_count"], 2)

    def test_manual_attachment_outside_three_day_window_requires_confirmation_and_is_reported(self):
        import hashlib

        class FakePdf:
            is_encrypted = False

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def __len__(self):
                return 1

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = root / "ENTRADAS"
            pending = root / "PENDENTES"
            entry.mkdir()
            pending.mkdir()
            aso = entry / "aso.pdf"
            exam = entry / "laudo_retorno_clinica.pdf"
            aso.write_bytes(b"%PDF-aso")
            exam.write_bytes(b"%PDF-laudo-retorno")
            engine = SimpleNamespace(
                ENTRY_DIR=entry,
                PENDING_DIR=pending,
                fitz=SimpleNamespace(open=lambda _path: FakePdf()),
                file_sha256=lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                ASO_EXAM_DATE_WINDOW_DAYS=3,
                _signed_date_difference_days=lambda _document_date, _aso_date: 4,
            )
            source_item = {
                "source": str(exam),
                "date": "18.01.2026",
                "row_index": 0,
                "ready": False,
            }
            target_item = {
                "is_upseg_group": True,
                "aso_source": str(aso),
                "employee": "COLABORADOR TESTE",
                "folder_name": "COLABORADOR TESTE",
                "date": "14.01.2026",
                "attendance_type": "PERIÓDICO",
                "ready": True,
                "exam_sources": [str(aso)],
                "source_files": [str(aso)],
                "source_count": 1,
                "unique_pages": 1,
                "row_index": 1,
            }
            source_row = {"Arquivo original": exam.name}
            target_row = {"Arquivo original": aso.name}
            analysis = {
                "items": [source_item, target_item],
                "results": [source_row, target_row],
            }

            with self.assertRaisesRegex(ValueError, "confirme a exceção de data"):
                attach_pending_pdf(analysis, 0, 1, engine)

            self.assertIsNone(source_item.get("manual_attached_to"))
            self.assertEqual(len(target_item["source_files"]), 1)

            attach_pending_pdf(
                analysis, 0, 1, engine, confirm_outside_window=True
            )

            self.assertEqual(source_item["manual_attached_to"], 1)
            self.assertIn(str(exam.resolve()), target_item["source_files"])
            self.assertEqual(
                target_item["manual_date_window_exceptions"][0]["delta_days"], 4
            )
            self.assertIn("laudo_retorno_clinica.pdf", target_row["Documentos associados fora da janela de 3 dias"])
            self.assertIn("EXCEÇÃO MANUAL CONFIRMADA", target_row["Status da associação por data"])
            self.assertIn("EXCEÇÃO DE DATA CONFIRMADA", source_row["Resultado"])

    def test_quantity_only_date_review_error_remains_resolvable_in_central(self):
        item = self._package(ready=False)
        item["date_review_required"] = False
        item["date_review_approved"] = True
        item["date_review_base_errors"] = [
            "Não há quantidade suficiente de laudos distintos para montar o prontuário"
        ]
        row = {"Resultado": "CONFERIR — Não há quantidade suficiente de laudos distintos para montar o prontuário"}
        self.assertTrue(_safe_package_target(item, row))
        self.assertTrue(_quantity_blocked(item, row))

    def test_manual_release_requires_explicit_confirmation(self):
        item = self._package(ready=False)
        row = {"Resultado": "CONFERIR - Não há quantidade suficiente de laudos distintos"}
        analysis = {"items": [item], "results": [row]}
        with self.assertRaises(ValueError):
            confirm_blocked_package(analysis, 0, confirmed=False)


if __name__ == "__main__":
    unittest.main()
