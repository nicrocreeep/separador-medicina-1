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
    def test_window_is_configured_to_five_days(self):
        self.assertEqual(ASO_EXAM_DATE_WINDOW_DAYS, 5)

    def test_same_day_and_five_days_after_are_accepted(self):
        self.assertTrue(_within_aso_exam_date_window("2026-10-09", "2026-10-09"))
        self.assertTrue(_within_aso_exam_date_window("2026-10-14", "2026-10-09"))

    def test_five_days_before_is_accepted(self):
        self.assertTrue(_within_aso_exam_date_window("2026-10-04", "2026-10-09"))

    def test_six_days_on_either_side_are_rejected(self):
        self.assertFalse(_within_aso_exam_date_window("2026-10-15", "2026-10-09"))
        self.assertFalse(_within_aso_exam_date_window("2026-10-03", "2026-10-09"))

    def test_invalid_dates_are_rejected(self):
        self.assertFalse(_within_aso_exam_date_window("data ilegível", "2026-10-09"))
        self.assertFalse(_within_aso_exam_date_window("2026-10-10", ""))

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
