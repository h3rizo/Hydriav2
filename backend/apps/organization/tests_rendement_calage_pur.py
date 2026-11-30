"""Tests purs des formules de rendement et de calage sans initialiser Django."""
import unittest
from datetime import date

from apps.billing import seuils_compteurs as sc


class RendementCalageTests(unittest.TestCase):
    def test_cas_fierenana_1(self):
        periode = sc.Periode(
            date_fin=date(2026, 9, 29), jours=35,
            volume_tete=127.99, volume_aval=140.57, nb_points=6,
        )
        resultat = sc.calculer_rendement_cale(periode, sc.STABLE, -105, 59)

        self.assertAlmostEqual(sc.rendement_brut(127.99, 140.57), 109.8, places=1)
        self.assertAlmostEqual(sc.ecart_signe(127.99, 140.57), -9.8, places=1)
        self.assertAlmostEqual(
            sc.calculer_ecart_l_point_jour(127.99, 140.57, 35, 6), -59.9, places=1,
        )
        self.assertEqual(resultat['offset_l_point_jour'], 105)
        self.assertEqual((resultat['bande_basse_calee'], resultat['bande_haute_calee']), (0, 164))
        self.assertAlmostEqual(resultat['ecart_l_point_jour_cale'], 45.1, places=1)
        self.assertAlmostEqual(resultat['volume_tete_cale'], 150.04, places=2)
        self.assertAlmostEqual(resultat['rendement_cale'], 93.7, places=1)

    def test_calage_preserve_appartenance_a_la_bande(self):
        lower, upper = -105.0, 59.0
        for measured in (-200, -105, -59.9, 0, 59, 100):
            with self.subTest(measured=measured):
                periode = sc.Periode(
                    date(2026, 9, 29), 35, 127.99, 140.57, nb_points=6,
                )
                calibrated = sc.calculer_rendement_cale(
                    periode, sc.STABLE, lower, upper,
                )
                offset = calibrated['offset_l_point_jour']
                self.assertEqual(
                    sc.dans_bande(measured, lower, upper),
                    sc.dans_bande(
                        measured + offset,
                        calibrated['bande_basse_calee'],
                        calibrated['bande_haute_calee'],
                    ),
                )


    def test_categories_non_autorisees_non_calees(self):
        periode = sc.Periode(date(2026, 9, 29), 35, 127.99, 140.57, nb_points=6)
        for categorie in (
            sc.INSTABLE, sc.DONNEES_INSUFFISANTES, sc.SAISIE_A_VERIFIER,
            sc.A_REMPLACER, sc.JAMAIS_RELEVE,
        ):
            with self.subTest(categorie=categorie):
                self.assertFalse(sc.calculer_rendement_cale(periode, categorie, -105, 59)['calable'])


if __name__ == '__main__':
    unittest.main()
