import unittest

from modules.manual_review import (
    ATTACHMENT_TYPES,
    _append_unique_csv_value,
    _safe_package_target,
    _quantity_blocked_upseg_packages,
)


class ManualReviewSafetyTests(unittest.TestCase):
    def _item(self):
        return {
            "is_upseg_group": True,
            "aso_source": "/tmp/aso.pdf",
            "employee": "COLABORADOR TESTE",
            "folder_name": "COLABORADOR TESTE",
            "date": "14.01.2026",
            "attendance_type": "DEMISSIONAL",
            "ready": True,
        }

    def test_ready_confirmed_package_is_valid_target(self):
        self.assertTrue(_safe_package_target(self._item(), {}))

    def test_pending_date_review_blocks_manual_attachment(self):
        item = self._item()
        item["date_review_required"] = True
        item["date_review_approved"] = False
        self.assertFalse(_safe_package_target(item, {}))

    def test_missing_identity_blocks_manual_attachment(self):
        item = self._item()
        item["employee"] = ""
        self.assertFalse(_safe_package_target(item, {}))

    def test_only_quantity_block_can_be_released_by_manual_attachment(self):
        item = self._item()
        item["ready"] = False
        row = {"Resultado": "CONFERIR - Não há quantidade suficiente de laudos distintos"}
        self.assertTrue(_safe_package_target(item, row))
        row["Resultado"] = "CONFERIR - CPF e nome não foram confirmados"
        self.assertFalse(_safe_package_target(item, row))

    def test_quantity_blocked_upseg_package_is_exposed_for_manual_review(self):
        item = self._item()
        item["ready"] = False
        item["row_index"] = 0
        item["exam_sources"] = ["/tmp/hemograma.pdf"]
        row = {"Resultado": "CONFERIR - Não há quantidade suficiente de laudos distintos para montar o prontuário"}
        result = _quantity_blocked_upseg_packages({"items": [item], "results": [row]})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][1]["employee"], "COLABORADOR TESTE")

    def test_checklist_alert_alone_is_not_a_quantity_blocker(self):
        item = self._item()
        item["ready"] = False
        item["row_index"] = 0
        row = {"Resultado": "CONFERIR - Exames não localizados no checklist"}
        self.assertEqual(_quantity_blocked_upseg_packages({"items": [item], "results": [row]}), [])

    def test_lombosacral_manual_classification_exists(self):
        self.assertEqual(ATTACHMENT_TYPES["Raio X da coluna lombossacra"], "RX_COLUNA_LOMBO_SACRA")

    def test_csv_note_is_not_duplicated(self):
        row = {"Classificações manuais": "PDF A: Audiometria"}
        _append_unique_csv_value(row, "Classificações manuais", "PDF A: Audiometria")
        self.assertEqual(row["Classificações manuais"], "PDF A: Audiometria")


if __name__ == "__main__":
    unittest.main()
