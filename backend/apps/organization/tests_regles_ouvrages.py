from django.test import SimpleTestCase

from apps.organization.regles_ouvrages import anomalies_ouvrage


class ReglesOuvragesTests(SimpleTestCase):
    def test_sam_relie_a_un_branchement(self):
        self.assertEqual(anomalies_ouvrage('SAM', 1, {'Branchement': 1}, 0), [])
        self.assertTrue(anomalies_ouvrage('SAM', 1, {'PMH': 1}, 0))

    def test_pmh_conforme(self):
        self.assertEqual(anomalies_ouvrage('PPMH', 1, {'PMH': 1}, 0), [])

    def test_pmh_sans_point_ni_equipement(self):
        msgs = anomalies_ouvrage('FPMH', 0, {}, 2)
        self.assertEqual(len(msgs), 2)

    def test_pmh_avec_point_sans_type_et_mauvais_type(self):
        self.assertIn("1 point(s) d'eau sans type", anomalies_ouvrage('PMH', 1, {'': 1}, 0))
        self.assertTrue(any('incompatible' in m for m in anomalies_ouvrage('PMH', 1, {'BF': 1}, 0)))

    def test_reseau_accepte_branchement_et_kiosque(self):
        self.assertEqual(anomalies_ouvrage('AEPG', 3, {'BF': 1, 'BP': 1, 'Kiosque': 1}, 5), [])
        self.assertTrue(anomalies_ouvrage('AEPG', 1, {'Puits': 1}, 0))

    def test_terrain_sans_point(self):
        self.assertEqual(anomalies_ouvrage('Terrain', 0, {}, 0), [])
        self.assertTrue(anomalies_ouvrage('Terrain', 1, {'PMH': 1}, 0))
