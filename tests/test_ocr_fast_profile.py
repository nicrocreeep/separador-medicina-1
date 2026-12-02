from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules import engine


class FakeOCR:
    def __call__(self, image):
        return SimpleNamespace(txts=("OCR_COMPLEMENTAR_TESTE",))


def _make_text_pdf(path: Path) -> Path:
    with engine.fitz.open() as document:
        page = document.new_page(width=595, height=842)
        text = (
            "ATESTADO DE SAUDE OCUPACIONAL DADOS DO COLABORADOR CPF DATA DO EXAME "
            "MEDICINA DO TRABALHO RESULTADO DO EXAME "
        ) * 12
        page.insert_textbox(engine.fitz.Rect(25, 25, 570, 810), text, fontsize=7)
        document.save(path)
    return path


def test_profile_change_resets_loaded_ocr_engine():
    engine.set_ocr_profile("balanced")
    engine._ocr_engine = object()
    engine.set_ocr_profile("fast")
    try:
        assert engine._ocr_engine is None
        assert engine._ocr_error is None
        assert engine._ocr_profile == "fast"
    finally:
        engine.set_ocr_profile("balanced")


def test_balanced_and_fast_profiles_use_separate_checkpoints(tmp_path):
    pdf = _make_text_pdf(tmp_path / "profile.pdf")
    engine.set_ocr_profile("balanced")
    balanced_path, _ = engine._ocr_checkpoint_path(pdf, tmp_path / "cache")
    engine.set_ocr_profile("fast")
    try:
        fast_path, _ = engine._ocr_checkpoint_path(pdf, tmp_path / "cache")
        assert balanced_path != fast_path
        assert "balanced" in balanced_path.name
        assert "fast" in fast_path.name
    finally:
        engine.set_ocr_profile("balanced")


def test_fast_profile_skips_second_pass_for_text_rich_digital_page(tmp_path):
    pdf = _make_text_pdf(tmp_path / "digital.pdf")
    engine.set_ocr_profile("fast")
    try:
        with patch.object(engine, "_page_has_large_embedded_image", return_value=False), \
             patch.object(engine, "get_ocr_engine") as get_engine:
            pages, method = engine.extract_pdf_pages(pdf, force_ocr=True)
        get_engine.assert_not_called()
        assert pages and "ATESTADO DE SAUDE OCUPACIONAL" in pages[0]
        assert "perfil rápido" in method
    finally:
        engine.set_ocr_profile("balanced")


def test_fast_profile_keeps_ocr_for_pages_with_large_embedded_images(tmp_path):
    pdf = _make_text_pdf(tmp_path / "image_document.pdf")
    engine.set_ocr_profile("fast")
    fake_engine = FakeOCR()
    engine._ocr_engine = fake_engine
    engine._ocr_error = None
    try:
        with patch.object(engine, "_page_has_large_embedded_image", return_value=True):
            pages, method = engine.extract_pdf_pages(pdf, force_ocr=True)
        assert "OCR_COMPLEMENTAR_TESTE" in pages[0]
        assert "OCR local" in method
    finally:
        engine.set_ocr_profile("balanced")


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
