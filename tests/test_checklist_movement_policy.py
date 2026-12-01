import unittest

from modules.engine import apply_checklist_movement_result


class ChecklistMovementPolicyTests(unittest.TestCase):
    def test_missing_exam_does_not_block_and_is_reported(self):
        item = {
            "exam_checklist": {
                "state": "faltando",
                "missing": ["Hemograma", "Glicemia"],
                "uncertain": [],
            }
        }
        row = {}
        status = apply_checklist_movement_result(
            item, row, "PACOTE AGRUPADO — PRONTUARIO + ASO CRIADOS"
        )
        self.assertEqual(status, "MOVIMENTADO COM RESSALVAS")
        self.assertIn("Hemograma", row["Resultado"])
        self.assertIn("Glicemia", row["Exames não localizados no momento da movimentação"])
        self.assertIn("NÃO BLOQUEIAM", row["Política de movimentação do checklist"])

    def test_inconclusive_match_does_not_block_and_is_reported(self):
        item = {
            "exam_checklist": {
                "state": "inconclusivo",
                "missing": [],
                "uncertain": ["Região da radiografia não identificada"],
            }
        }
        row = {}
        status = apply_checklist_movement_result(item, row, "MOVIDO")
        self.assertEqual(status, "MOVIMENTADO COM RESSALVAS")
        self.assertIn("inconclusivo", row["Resultado"].lower())
        self.assertIn("Região da radiografia", row["Correspondências inconclusivas no momento da movimentação"])

    def test_complete_checklist_is_marked_complete(self):
        item = {"exam_checklist": {"state": "completo", "missing": [], "uncertain": []}}
        row = {}
        status = apply_checklist_movement_result(item, row, "MOVIDO")
        self.assertEqual(status, "MOVIMENTADO — CHECKLIST COMPLETO")
        self.assertIn("CHECKLIST COMPLETO", row["Resultado"])

    def test_no_exam_marked_is_not_called_missing(self):
        item = {"exam_checklist": {"state": "nenhum_marcado", "missing": [], "uncertain": []}}
        row = {}
        status = apply_checklist_movement_result(item, row, "MOVIDO")
        self.assertEqual(status, "MOVIMENTADO — SEM EXAMES MARCADOS")
        self.assertNotEqual(status, "MOVIMENTADO COM RESSALVAS")

    def test_missing_and_uncertain_are_both_preserved(self):
        item = {
            "exam_checklist": {
                "state": "faltando",
                "missing": ["Hemograma"],
                "uncertain": ["Raio X sem região confirmada"],
            }
        }
        row = {}
        status = apply_checklist_movement_result(item, row, "MOVIDO")
        self.assertEqual(status, "MOVIMENTADO COM RESSALVAS")
        self.assertIn("Hemograma", row["Resultado"])
        self.assertIn("Raio X sem região confirmada", row["Resultado"])

    def test_policy_does_not_overwrite_identity_or_association_blockers(self):
        # A política é chamada apenas depois que o mecanismo seguro já decidiu mover.
        # Ela classifica o resultado, mas não altera o campo ready nem libera pendências.
        item = {
            "ready": False,
            "exam_checklist": {"state": "faltando", "missing": ["Hemograma"], "uncertain": []},
        }
        row = {}
        apply_checklist_movement_result(item, row, "MOVIDO")
        self.assertFalse(item["ready"])
        self.assertEqual(row["Situação do dossiê"], "MOVIMENTADO COM RESSALVAS")


if __name__ == "__main__":
    unittest.main()
