from __future__ import annotations

import unittest

from modules.engine import (
    _detect_checklist_exam_keys,
    compare_aso_exam_checklist,
    extract_aso_requested_exam_details,
    page_exam_keys,
)


class ChecklistExamAliasTests(unittest.TestCase):
    def test_aso_ocr_variants_are_mapped_without_unmapped_warning(self):
        aso_text = """
        REALIZOU OS SEGUINTES EXAMES COMPLEMENTARES
        (X) RAO X coluna lombo-saca
        (X) URINA(ACETONA)
        (X) AUDIOMETRIA
        5 - CONCLUSÃO
        APTO
        """

        details = extract_aso_requested_exam_details(aso_text)

        self.assertTrue(details["reliable"])
        self.assertEqual(details["state"], "lido")
        self.assertEqual(
            details["keys"],
            {"RX_COLUNA_LOMBO_SACRA", "URINA_ACETONA", "AUDIOMETRIA"},
        )
        self.assertEqual(details["unmapped"], [])
        self.assertIn("Raio X da coluna lombossacra", details["labels"])
        self.assertIn("Urina (acetona)", details["labels"])

    def test_exact_and_correctly_spelled_lumbar_sacral_xray_are_recognized(self):
        for text in (
            "RAO X coluna lombo-saca",
            "RAIO X DA COLUNA LOMBO-SACRA",
            "RX DIGITAL DA COLUNA LOMBO SACRA",
        ):
            with self.subTest(text=text):
                keys = _detect_checklist_exam_keys(text)
                self.assertIn("RX_COLUNA_LOMBO_SACRA", keys)
                self.assertNotIn("RADIOGRAFIA", keys)

    def test_urine_acetone_is_recognized_in_aso_and_exam_report(self):
        self.assertIn("URINA_ACETONA", _detect_checklist_exam_keys("URINA(ACETONA)"))
        self.assertIn("URINA_ACETONA", page_exam_keys("URINA TIPO I - PESQUISA DE ACETONA. RESULTADO: NEGATIVO"))

    def test_audiometry_remains_missing_when_no_audiometry_document_is_present(self):
        aso_text = """
        EXAMES COMPLEMENTARES
        (X) RAO X coluna lombo-saca
        (X) URINA(ACETONA)
        (X) AUDIOMETRIA
        5 - CONCLUSÃO
        APTO
        """
        details = extract_aso_requested_exam_details(aso_text)
        result = compare_aso_exam_checklist(
            details,
            [
                {"full": "LAUDO RAIO X DA COLUNA LOMBO-SACRA. RESULTADO NORMAL."},
                {"full": "URINA (ACETONA). RESULTADO: NEGATIVO."},
            ],
        )

        self.assertEqual(result["state"], "faltando")
        self.assertEqual(result["missing"], ["Audiometria"])
        self.assertEqual(result["uncertain"], [])
        self.assertIn("Raio X da coluna lombossacra", result["found"])
        self.assertIn("Urina (acetona)", result["found"])


if __name__ == "__main__":
    unittest.main()
