from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    import pymupdf as fitz
except Exception:
    import fitz

from modules.engine import (
    _page_is_visually_blank_for_aso,
    create_single_page_aso_copy,
)


class ASOBlankPageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_pdf(self, name: str, page_contents: list[str | None]) -> Path:
        path = self.root / name
        document = fitz.open()
        for content in page_contents:
            page = document.new_page()
            if content:
                page.insert_text((60, 80), content)
        document.save(path)
        document.close()
        return path

    def test_trailing_blank_page_is_removed_only_from_copy(self):
        source = self._make_pdf("aso_two_pages.pdf", ["ASO - COLABORADOR TESTE", None])
        target = self.root / "aso_final.pdf"

        info = create_single_page_aso_copy(source, target)

        self.assertEqual(info["original_pages"], 2)
        self.assertEqual(info["kept_pages"], 1)
        self.assertEqual(info["blank_pages_removed"], 1)
        self.assertEqual(info["kept_page_numbers"], [1])
        self.assertEqual(len(fitz.open(target)), 1)
        self.assertEqual(len(fitz.open(source)), 2)

    def test_single_page_aso_is_preserved_byte_for_byte(self):
        source = self._make_pdf("aso_one_page.pdf", ["ASO - COLABORADOR TESTE"])
        target = self.root / "aso_copy.pdf"

        info = create_single_page_aso_copy(source, target)

        self.assertEqual(info["blank_pages_removed"], 0)
        self.assertEqual(source.read_bytes(), target.read_bytes())

    def test_two_content_pages_are_not_silently_discarded(self):
        source = self._make_pdf("aso_two_content_pages.pdf", ["ASO PAGE 1", "ASO PAGE 2"])
        target = self.root / "must_not_exist.pdf"

        with self.assertRaisesRegex(IOError, "2 página\\(s\\) com conteúdo"):
            create_single_page_aso_copy(source, target)

        self.assertFalse(target.exists())
        self.assertEqual(len(fitz.open(source)), 2)

    def test_page_with_visual_content_without_text_is_preserved(self):
        source = self.root / "visual_only.pdf"
        document = fitz.open()
        page = document.new_page()
        page.draw_rect(fitz.Rect(50, 50, 500, 700), color=(0, 0, 0), width=2)
        document.save(source)
        document.close()

        with fitz.open(source) as check:
            self.assertFalse(_page_is_visually_blank_for_aso(check[0]))

    def test_page_with_only_scan_noise_is_treated_as_blank(self):
        source = self.root / "scan_noise.pdf"
        document = fitz.open()
        page = document.new_page()
        page.draw_circle((100, 100), 0.2, color=(0, 0, 0), fill=(0, 0, 0))
        document.save(source)
        document.close()

        with fitz.open(source) as check:
            self.assertTrue(_page_is_visually_blank_for_aso(check[0]))


if __name__ == "__main__":
    unittest.main()
