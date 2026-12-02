from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.engine import (
    ASO_EXAM_DATE_WINDOW_DAYS,
    _deduplicate_aso_anchors,
    _within_aso_exam_date_window,
)


class ASODateWindowTests(unittest.TestCase):
    def test_window_is_configured_to_three_days(self):
        self.assertEqual(ASO_EXAM_DATE_WINDOW_DAYS, 3)

    def test_same_day_and_three_days_after_are_accepted(self):
        self.assertTrue(_within_aso_exam_date_window("2026-10-09", "2026-10-09"))
        self.assertTrue(_within_aso_exam_date_window("2026-10-12", "2026-10-09"))

    def test_three_days_before_is_accepted(self):
        self.assertTrue(_within_aso_exam_date_window("2026-10-06", "2026-10-09"))

    def test_four_days_on_either_side_are_rejected(self):
        self.assertFalse(_within_aso_exam_date_window("2026-10-13", "2026-10-09"))
        self.assertFalse(_within_aso_exam_date_window("2026-10-05", "2026-10-09"))

    def test_invalid_dates_are_rejected(self):
        self.assertFalse(_within_aso_exam_date_window("data ilegível", "2026-10-09"))
        self.assertFalse(_within_aso_exam_date_window("2026-10-10", ""))


    def test_date_approval_resolves_window_but_leaves_quantity_only_block_for_central(self):
        item = {
            "date_review_candidates": [{
                "filename": "hemograma.pdf",
                "exam_date": "2026-10-10",
                "aso_date": "2026-10-09",
                "delta_days": 1,
            }],
            "date_review_required": True,
            "date_review_approved": False,
            "date_review_base_errors": [
                "Não há quantidade suficiente de laudos distintos para montar o prontuário"
            ],
            "can_be_ready_after_date_review": True,
            "ready": False,
            "employee": "COLABORADOR TESTE",
            "attendance_type": "DEMISSIONAL",
            "date": "09.10.2026",
            "row_index": 0,
        }
        row = {
            "Resultado": "CONFERIR — associação com diferença de até 3 dias aguardando confirmação manual",
            "Correspondências para conferência": "",
        }
        analysis = {"items": [item], "results": [row]}

        from modules.engine import apply_date_review_approvals
        apply_date_review_approvals(analysis, {0: True})

        self.assertFalse(item["date_review_required"])
        self.assertTrue(item["date_review_approved"])
        self.assertFalse(item["ready"])
        self.assertIn("quantidade suficiente de laudos distintos", row["Resultado"].casefold())
        self.assertIn("CONFIRMADA MANUALMENTE", row["Status da associação por data"])

    def test_identical_asos_are_one_anchor_and_duplicate_path_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "aso_a.pdf"
            duplicate = root / "aso_b.pdf"
            different = root / "aso_c.pdf"
            first.write_bytes(b"same aso bytes")
            duplicate.write_bytes(b"same aso bytes")
            different.write_bytes(b"different aso bytes")

            anchors = [
                {"path": first, "name": "COLABORADOR TESTE"},
                {"path": duplicate, "name": "COLABORADOR TESTE"},
                {"path": different, "name": "OUTRO COLABORADOR"},
            ]

            result = _deduplicate_aso_anchors(anchors)

            self.assertEqual(len(result), 2)
            self.assertEqual(result[0]["path"], first)
            self.assertEqual(result[0]["duplicate_aso_paths"], [duplicate])
            self.assertEqual(result[1]["duplicate_aso_paths"], [])


if __name__ == "__main__":
    unittest.main()
