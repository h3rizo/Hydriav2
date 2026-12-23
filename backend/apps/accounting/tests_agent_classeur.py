"""Correction d'une cellule du classeur d'avant 2025 par l'agent DiameX.

    python -m unittest apps.accounting.tests_agent_classeur
"""
import unittest

from diamex_local_agent import _replace_ooxml_cell

LIGNE = b'<row r="5"><c r="P5" s="5"/><c r="Q5" s="5"/><c r="V5" t="s"><v>185</v></c><c r="W5"><v>2017</v></c></row>'


class RemplacerCelluleTests(unittest.TestCase):
    def test_une_cellule_vide_ne_fait_pas_disparaitre_ses_voisines(self):
        self.assertEqual(_replace_ooxml_cell(LIGNE, 'P5', 12), LIGNE.replace(b'<c r="P5" s="5"/>', b'<c r="P5" s="5"><v>12</v></c>'))

    def test_cellule_remplie(self):
        self.assertEqual(_replace_ooxml_cell(LIGNE, 'V5', None), LIGNE.replace(b'<c r="V5" t="s"><v>185</v></c>', b'<c r="V5"></c>'))


if __name__ == '__main__':
    unittest.main()
