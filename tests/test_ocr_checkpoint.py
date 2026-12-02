from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules import engine


class OCRCheckpointTests(unittest.TestCase):
    def test_completed_pdf_read_is_reused_after_memory_cache_is_lost(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pdf = root / "laudo.pdf"
            pdf.write_bytes(b"%PDF-checkpoint-test")
            cache_dir = root / "OCR_CHECKPOINTS"

            with patch.object(engine, "extract_pdf_pages", return_value=(["TEXTO DA PAGINA 1"], "OCR local")) as reader:
                first = engine._cached_pdf_read(pdf, {}, checkpoint_dir=cache_dir)
                second = engine._cached_pdf_read(pdf, {}, checkpoint_dir=cache_dir)

            self.assertEqual(first, second)
            self.assertEqual(first[0], ["TEXTO DA PAGINA 1"])
            reader.assert_called_once()

    def test_checkpoint_is_invalidated_when_pdf_content_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pdf = root / "laudo.pdf"
            cache_dir = root / "OCR_CHECKPOINTS"
            pdf.write_bytes(b"%PDF-version-one")

            with patch.object(
                engine,
                "extract_pdf_pages",
                side_effect=[
                    (["TEXTO V1"], "OCR local"),
                    (["TEXTO V2"], "OCR local"),
                ],
            ) as reader:
                first = engine._cached_pdf_read(pdf, {}, checkpoint_dir=cache_dir)
                pdf.write_bytes(b"%PDF-version-two")
                second = engine._cached_pdf_read(pdf, {}, checkpoint_dir=cache_dir)

            self.assertEqual(first[0], ["TEXTO V1"])
            self.assertEqual(second[0], ["TEXTO V2"])
            self.assertEqual(reader.call_count, 2)

    def test_base_and_complementary_ocr_use_separate_checkpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pdf = root / "aso.pdf"
            pdf.write_bytes(b"%PDF-force-checkpoint")
            cache_dir = root / "OCR_CHECKPOINTS"

            self.assertTrue(engine._save_ocr_checkpoint(
                pdf, cache_dir, ["TEXTO BASE"], "Texto do PDF", force_ocr=False
            ))
            self.assertTrue(engine._save_ocr_checkpoint(
                pdf, cache_dir, ["TEXTO BASE + OCR"], "Texto + OCR", force_ocr=True
            ))

            self.assertEqual(
                engine._load_ocr_checkpoint(pdf, cache_dir, force_ocr=False),
                (["TEXTO BASE"], "Texto do PDF"),
            )
            self.assertEqual(
                engine._load_ocr_checkpoint(pdf, cache_dir, force_ocr=True),
                (["TEXTO BASE + OCR"], "Texto + OCR"),
            )


if __name__ == "__main__":
    unittest.main()
