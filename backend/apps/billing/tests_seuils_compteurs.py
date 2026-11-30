"""Tests du module seuils_compteurs (series synthetiques calees sur les valeurs de controle).

Lancer : python -m unittest apps.billing.tests_seuils_compteurs  (depuis backend/)
"""
import unittest
from datetime import date, timedelta

from apps.billing import seuils_compteurs as sc


def serie(ecarts, tete=100.0, jours=30, debut=date(2025, 9, 1)):
    """Construit des periodes dont l'ecart signe vaut exactement `ecarts`."""
    periodes = []
    for i, e in enumerate(ecarts):
        periodes.append(sc.Periode(
            date_fin=debut + timedelta(days=jours * (i + 1)),
            jours=jours,
            volume_tete=tete,
            volume_aval=tete * (1 - e / 100.0),
        ))
    return periodes


def seuil_valide(proposition):
    return sc.Seuil(proposition.categorie, proposition.ecart_reference, proposition.tolerance, valide=True)


class PropositionTests(unittest.TestCase):
    def test_stable_avec_biais(self):  # Ankazondandy_2
        p = sc.proposer_seuil(serie([-9, -8, -7.6, -7, -6, -7.6, -8.2]))
        self.assertEqual(p.categorie, sc.STABLE)
        self.assertAlmostEqual(p.ecart_reference, -7.6, places=1)
        self.assertEqual(p.tolerance, 10)

    def test_stable_proche_de_zero(self):  # Mangarivotra_2
        p = sc.proposer_seuil(serie([-3, -1, -0.8, 0.5, 1.5, -0.8, 2]))
        self.assertEqual(p.categorie, sc.STABLE)
        self.assertAlmostEqual(p.ecart_reference, -0.8, places=1)
        self.assertEqual(p.tolerance, 10)

    def test_ecart_structurel(self):  # Vohilengo_1 (fenetre depuis 01/09/2025)
        ecarts = [24.78, 29.5, 34.22, 29.5, 29.5, 24.78, 34.22]
        avant = serie([-50, 80], debut=date(2025, 5, 1))  # hors fenetre
        p = sc.proposer_seuil(avant + serie(ecarts), depuis=date(2025, 9, 1))
        self.assertEqual(p.categorie, sc.ECART_STRUCTUREL)
        self.assertAlmostEqual(p.ecart_reference, 29.5, places=1)
        self.assertAlmostEqual(p.tolerance, 14, delta=0.5)

    def test_instable(self):  # Mangarivotra_3
        p = sc.proposer_seuil(serie([-60, 40, 90, -30, 70, 5, -80]))
        self.assertEqual(p.categorie, sc.INSTABLE)
        self.assertGreater(p.dispersion, 10)

    def test_donnees_insuffisantes_et_jamais_releve(self):
        self.assertEqual(sc.proposer_seuil(serie([1, 2, 3])).categorie, sc.DONNEES_INSUFFISANTES)
        self.assertEqual(sc.proposer_seuil([]).categorie, sc.JAMAIS_RELEVE)

    def test_index_fige_propose_a_remplacer(self):  # Vohilengo_2
        figees = [sc.Periode(date(2025, 9, 1) + timedelta(days=30 * i), 30, 0.0, 12.0) for i in range(6)]
        p = sc.proposer_seuil(figees)
        self.assertIn(sc.A_REMPLACER, p.alertes)
        self.assertEqual(p.categorie, sc.A_REMPLACER)

    def test_saisie_suspecte_signalee(self):
        periodes = serie([0, 1, 2, 3, 4, 5])
        periodes.append(sc.Periode(date(2026, 6, 1), 30, 100.0, -5.0))
        self.assertIn(sc.SAISIE_A_VERIFIER, sc.proposer_seuil(periodes).alertes)
        periodes = serie([0, 1, 2, 3, 4, 5])
        periodes.append(sc.Periode(date(2026, 6, 1), 30, 400.0, 400.0))
        self.assertIn(sc.SAISIE_A_VERIFIER, sc.proposer_seuil(periodes).alertes)

    def test_periodes_a_verifier_exclues(self):
        periodes = serie([0, 1, 2, 3, 4, 5])
        periodes[2].a_verifier = True
        self.assertEqual(sc.proposer_seuil(periodes).nb_periodes_valides, 5)


class RendementEtCalageTests(unittest.TestCase):
    def test_rendement_brut_et_ecart_relatif_signe(self):
        self.assertAlmostEqual(sc.rendement_brut(127.99, 140.57), 109.829, places=2)
        self.assertAlmostEqual(sc.ecart_signe(127.99, 140.57), -9.829, places=2)
        self.assertIsNone(sc.rendement_brut(0.1, 1.0))

    def test_cas_fierenana_1_rendement_cale(self):
        periode = sc.Periode(
            date_fin=date(2026, 9, 29), jours=35,
            volume_tete=127.99, volume_aval=140.57, nb_points=6,
        )
        resultat = sc.calculer_rendement_cale(
            periode, sc.STABLE, borne_basse=-105, borne_haute=59,
        )
        self.assertEqual(resultat['offset_l_point_jour'], 105)
        self.assertEqual(resultat['bande_basse_calee'], 0)
        self.assertEqual(resultat['bande_haute_calee'], 164)
        self.assertAlmostEqual(resultat['ecart_l_point_jour_cale'], 45.0952, places=3)
        self.assertAlmostEqual(resultat['volume_tete_cale'], 150.04, places=2)
        self.assertAlmostEqual(resultat['rendement_cale'], 93.69, places=1)
        self.assertAlmostEqual(sc.rendement_brut(127.99, 140.57), 109.83, places=1)
        self.assertAlmostEqual((127.99 - 140.57) * 1000 / 35 / 6, -59.9048, places=3)

    def test_calage_preserve_appartenance_a_la_bande(self):
        borne_basse, borne_haute = -105.0, 59.0
        offset = max(0.0, -borne_basse)
        periodes = [
            sc.Periode(date(2026, 1, 1) + timedelta(days=30 * i), 30, 100.0, 100.0 - ecart,
                       nb_points=1)
            for i, ecart in enumerate((-150.0, -105.0, -59.9, 0.0, 59.0, 100.0))
        ]
        for periode in periodes:
            mesure = (periode.volume_tete - periode.volume_aval) * 1000 / periode.jours / periode.nb_points
            with self.subTest(mesure=mesure):
                self.assertEqual(
                    sc.dans_bande(mesure, borne_basse, borne_haute),
                    sc.dans_bande(mesure + offset, borne_basse + offset, borne_haute + offset),
                )
                periode_calage = sc.Periode(
                    periode.date_fin, periode.jours, periode.volume_tete, periode.volume_aval,
                    nb_points=periode.nb_points,
                )
                resultat = sc.calculer_rendement_cale(
                    periode_calage, sc.STABLE, borne_basse, borne_haute,
                )
                self.assertEqual(
                    sc.dans_bande(mesure, borne_basse, borne_haute),
                    sc.dans_bande(
                        resultat['ecart_l_point_jour_cale'],
                        resultat['bande_basse_calee'],
                        resultat['bande_haute_calee'],
                    ),
                )
                # Translation des bornes et mesure n'altère pas les conditions
                # de rupture tête/aval quand la décision s'exprime en L/pt/j.
                self.assertEqual(resultat['ecart_l_point_jour_cale'], mesure + offset)

    def test_calage_indisponible_hors_categories_autorisees(self):
        periode = sc.Periode(date(2026, 9, 29), 35, 127.99, 140.57, nb_points=6)
        for categorie in (sc.INSTABLE, sc.DONNEES_INSUFFISANTES, sc.SAISIE_A_VERIFIER, sc.A_REMPLACER, sc.JAMAIS_RELEVE):
            with self.subTest(categorie=categorie):
                self.assertFalse(sc.calculer_rendement_cale(periode, categorie, -105, 59)['calable'])


class ClassementTests(unittest.TestCase):
    def test_anosy_reel_quatre_periodes(self):  # donnees reelles de l'export, 4 periodes valides
        historique = [
            sc.Periode(date(2025, 11, 24), 28, 112.84, 108.78),
            sc.Periode(date(2025, 12, 18), 24, 85.81, 86.05),
            sc.Periode(date(2026, 1, 26), 39, 137.51, 126.52),
            sc.Periode(date(2026, 2, 24), 29, 107.49, 121.7),
        ]
        p = sc.proposer_seuil(historique, jusqu_a=date(2026, 2, 24))
        self.assertEqual(p.categorie, sc.STABLE)
        self.assertAlmostEqual(p.ecart_reference, 1.7, places=1)
        self.assertAlmostEqual(p.tolerance, 12.3, delta=0.2)
        seuil = seuil_valide(p)
        self.assertEqual(sc.classer_periode(sc.Periode(date(2026, 4, 28), 35, 195.1, 144.08), seuil), sc.RUPTURE_TETE)
        self.assertEqual(sc.classer_periode(sc.Periode(date(2026, 5, 28), 30, 207.1, 86.99), seuil), sc.RUPTURE_TETE)
        self.assertEqual(sc.classer_periode(sc.Periode(date(2026, 3, 24), 28, 108.53, 97.68), seuil), sc.NORME)

    def test_rupture_en_tete_anosy(self):  # Anosy_1_Anosy, fenetre jusqu'au 24/02/2026
        historique = serie([-6, -2, 0, 1.7, 3, 6, 9], debut=date(2025, 7, 28))
        fin_hist = historique[-1].date_fin
        p = sc.proposer_seuil(historique, jusqu_a=fin_hist)
        self.assertAlmostEqual(p.ecart_reference, 1.7, places=1)
        self.assertTrue(10 <= p.tolerance <= 14)
        seuil = seuil_valide(p)

        avril = sc.Periode(date(2026, 4, 28), 30, 100.0, 74.0)   # +26 %
        mai = sc.Periode(date(2026, 5, 28), 30, 100.0, 42.0)     # +58 %
        self.assertEqual(sc.classer_periode(avril, seuil), sc.RUPTURE_TETE)
        self.assertEqual(sc.classer_periode(mai, seuil), sc.RUPTURE_TETE)
        for periode in historique:
            self.assertEqual(sc.classer_periode(periode, seuil), sc.NORME)

    def test_rupture_en_aval(self):
        seuil = sc.Seuil(sc.STABLE, 0.0, 10.0, valide=True)
        self.assertEqual(sc.classer_periode(sc.Periode(date(2026, 1, 1), 30, 100.0, 140.0), seuil), sc.RUPTURE_AVAL)

    def test_plancher_evite_les_alertes_insignifiantes(self):
        seuil = sc.Seuil(sc.STABLE, 0.0, 10.0, valide=True)
        # 50 % d'ecart mais sur 1 m3 en 30 jours : 0,017 m3/jour < 0,3
        periode = sc.Periode(date(2026, 1, 1), 30, 1.0, 0.5)
        self.assertEqual(sc.classer_periode(periode, seuil), sc.NORME)
        self.assertEqual(sc.conclure_periode(periode, seuil).niveau, sc.BON)

    def test_conclusion_respecte_plancher_configure_du_compteur(self):
        seuil = sc.Seuil(sc.STABLE, 0.0, 10.0, plancher_m3_jour=0.05, valide=True)
        periode = sc.Periode(date(2026, 1, 1), 30, 100.0, 80.0)
        self.assertEqual(sc.classer_periode(periode, seuil), sc.RUPTURE_TETE)
        self.assertNotEqual(sc.conclure_periode(periode, seuil).niveau, sc.BON)

    def test_index_fige_jamais_bon(self):  # Vohilengo_2
        seuil = sc.Seuil(sc.STABLE, 0.0, 10.0, valide=True)
        fige = sc.Periode(date(2026, 1, 1), 30, 0.0, 12.0)
        quasi_nul = sc.Periode(date(2026, 1, 1), 30, 0.02, 0.0)
        self.assertEqual(sc.classer_periode(fige, seuil), sc.NON_EVALUABLE)
        self.assertEqual(sc.classer_periode(quasi_nul, seuil), sc.NON_EVALUABLE)

    def test_non_evaluable_sans_seuil_valide(self):
        periode = sc.Periode(date(2026, 1, 1), 30, 100.0, 100.0)
        self.assertEqual(sc.classer_periode(periode, None), sc.NON_EVALUABLE)
        propose = sc.Seuil(sc.STABLE, 0.0, 10.0, valide=False)
        self.assertEqual(sc.classer_periode(periode, propose), sc.NON_EVALUABLE)
        sans_seuil = sc.Seuil(sc.A_REMPLACER, None, None, valide=True)
        self.assertEqual(sc.classer_periode(periode, sans_seuil), sc.NON_EVALUABLE)

    def test_explication_et_affichage(self):
        self.assertTrue(sc.explication_requise(sc.RUPTURE_TETE))
        self.assertFalse(sc.explication_requise(sc.NORME))
        self.assertFalse(sc.explication_requise(sc.NON_EVALUABLE))
        self.assertEqual(sc.formater_pourcentage(1828450.0), '> 500 %')
        self.assertEqual(sc.formater_pourcentage(-7.64), '-7,6 %')


class ConclusionTests(unittest.TestCase):
    SEUIL = sc.Seuil(sc.STABLE, 0.0, 10.0, valide=True)

    def periode(self, tete, aval, jours=30):
        return sc.Periode(date(2026, 5, 28), jours, tete, aval)

    def test_dans_la_bande_ou_sous_le_plancher_reseau_bon(self):
        self.assertEqual(sc.conclure_periode(self.periode(100, 95), self.SEUIL, 10).niveau, sc.BON)
        # hors bande (50 %) mais 1 m3 en 30 jours : 0,02 m3/j < plancher
        self.assertEqual(sc.conclure_periode(self.periode(1.0, 0.5), self.SEUIL, 5).niveau, sc.BON)

    def test_les_quatre_niveaux_en_m3_par_jour(self):
        # 20 % d'ecart sur 30 j : exces = 0,2 * tete / 30
        self.assertEqual(sc.conclure_periode(self.periode(90, 72), self.SEUIL, 40).niveau, sc.ACCEPTABLE)   # 0,6 m3/j ; 0,015/pt
        self.assertEqual(sc.conclure_periode(self.periode(300, 240), self.SEUIL, 40).niveau, sc.INVESTIGUER)  # 2 m3/j
        self.assertEqual(sc.conclure_periode(self.periode(600, 480), self.SEUIL, 40).niveau, sc.ANORMAL)      # 4 m3/j

    def test_le_critere_par_point_d_eau_peut_aggraver(self):
        # 0,6 m3/j mais seulement 2 points d eau : 0,3 m3/point/j -> anormal
        c = sc.conclure_periode(self.periode(90, 72), self.SEUIL, 2)
        self.assertEqual(c.niveau, sc.ANORMAL)
        self.assertAlmostEqual(c.exces_m3_point_jour, 0.3, places=2)

    def test_sens_et_non_evaluable(self):
        self.assertEqual(sc.conclure_periode(self.periode(90, 144), self.SEUIL, 40).sens, 'aval')
        self.assertEqual(sc.conclure_periode(self.periode(300, 240), self.SEUIL, 40).sens, 'tete')
        self.assertEqual(sc.conclure_periode(self.periode(0.0, 12.0), self.SEUIL, 5).niveau, sc.NON_EVALUABLE)
        self.assertEqual(sc.conclure_periode(self.periode(100, 100), None, 5).niveau, sc.NON_EVALUABLE)

    def test_m3_par_jour_et_par_point(self):
        self.assertAlmostEqual(sc.m3_par_jour(90, 30), 3.0)
        self.assertAlmostEqual(sc.m3_par_point_jour(90, 30, 10), 0.3)
        self.assertIsNone(sc.m3_par_point_jour(90, 30, 0))
        self.assertIsNone(sc.m3_par_jour(90, 0))

    def test_anosy_mai_2026_anormal_avril_a_investiguer(self):
        seuil = sc.Seuil(sc.STABLE, 1.7, 12.3, valide=True)
        avril = sc.Periode(date(2026, 4, 28), 35, 195.1, 144.08)   # +26,2 %, 17 points
        mai = sc.Periode(date(2026, 5, 28), 30, 207.1, 86.99)      # +58 %
        self.assertEqual(sc.conclure_periode(avril, seuil, 17).niveau, sc.INVESTIGUER)
        self.assertEqual(sc.conclure_periode(mai, seuil, 17).niveau, sc.ANORMAL)


class CategoriesProduitTests(unittest.TestCase):
    """Categories du document de capitalisation."""

    def test_moins_de_5_releves_valides_donnees_insuffisantes(self):
        # 4 periodes = 5 releves (le premier est le releve initial) : suffisant
        self.assertEqual(sc.proposer_seuil(serie([1, 2, 3, 4])).categorie, sc.STABLE)
        self.assertEqual(sc.proposer_seuil(serie([1, 2, 3])).categorie, sc.DONNEES_INSUFFISANTES)

    def test_compteur_casse_a_remplacer_meme_sans_releve(self):
        self.assertEqual(sc.proposer_seuil(serie([1, 2, 3, 4, 5]), statut_compteur='en_panne').categorie, sc.A_REMPLACER)
        self.assertEqual(sc.proposer_seuil([], statut_compteur='hors_service').categorie, sc.A_REMPLACER)
        self.assertEqual(sc.proposer_seuil([]).categorie, sc.JAMAIS_RELEVE)

    def test_aval_negatif_ou_saut_aberrant_saisie_a_verifier(self):
        periodes = serie([0, 1, 2, 3, 4, 5])
        periodes.append(sc.Periode(date(2026, 6, 1), 30, 100.0, -5.0))
        p = sc.proposer_seuil(periodes)
        self.assertEqual(p.categorie, sc.SAISIE_A_VERIFIER)
        self.assertIsNotNone(p.ecart_reference)   # la reference reste calculee

    def test_priorite_a_remplacer_sur_saisie_a_verifier(self):
        periodes = serie([0, 1, 2, 3, 4])
        periodes.append(sc.Periode(date(2026, 6, 1), 30, 0.0, 12.0))     # index fige
        periodes.append(sc.Periode(date(2026, 7, 1), 30, 100.0, -5.0))   # aval negatif
        self.assertEqual(sc.proposer_seuil(periodes).categorie, sc.A_REMPLACER)

    def test_ecart_structurel_par_la_valeur_en_m3_point_jour(self):
        # ecart de 8 % seulement, mais 3 m3/jour pour 10 points = 0,3 m3/point/j > 0,10
        periodes = [sc.Periode(date(2026, 1, 1) + timedelta(days=30 * i), 30, 1125.0, 1035.0, nb_points=10)
                    for i in range(1, 7)]
        self.assertEqual(sc.proposer_seuil(periodes).categorie, sc.ECART_STRUCTUREL)
        sans = sc.proposer_seuil(periodes, seuils=sc.SeuilsM3Jour(ecart_structurel_m3_point_jour=0))
        self.assertEqual(sans.categorie, sc.STABLE)

    def test_libelles_et_descriptions_completes(self):
        self.assertEqual({c for c, _ in sc.CATEGORIES}, set(sc.CATEGORIES_DESCRIPTIONS))
        self.assertIn('Saisies à vérifier', dict(sc.CATEGORIES).values())


if __name__ == '__main__':
    unittest.main()
