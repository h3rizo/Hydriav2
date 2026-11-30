"""Analyse de consommation : mois absents complétés par l'année précédente (kiosques faibles, BP stables).

Lancer : python manage.py test apps.planning.tests_completion_annee_precedente --testrunner django.test.runner.DiscoverRunner
"""
from datetime import date
from types import SimpleNamespace
from unittest import TestCase

from apps.planning.views_analyse_consommation import (
    completer_avec_annee_precedente,
    repartir_volumes_pe_mois,
)


def releve(pe, jour, volume):
    return SimpleNamespace(point_eau_id=pe, datereleve=jour, volume_facture=volume)


class RepartitionTests(TestCase):
    def test_un_releve_mensuel_donne_un_volume_par_mois(self):
        volumes, jours = repartir_volumes_pe_mois([
            releve('a', date(2025, 1, 31), 10), releve('a', date(2025, 2, 28), 20),
        ], 2025)
        self.assertAlmostEqual(volumes['a'][2], 20, places=6)
        # même convention que la page : jours comptés bornes incluses (le 31/01 compte pour les deux relevés)
        self.assertAlmostEqual(volumes['a'][1], 10 * 31 / 30 + 20 / 28, places=6)
        self.assertEqual(jours['a'], 31 + 29)

    def test_un_releve_deborde_sur_les_mois_voisins_de_l_annee(self):
        # relevé de mars 2025 couvrant depuis décembre 2024 : seuls les jours de 2025 comptent
        volumes, _ = repartir_volumes_pe_mois([
            releve('a', date(2024, 12, 1), 5), releve('a', date(2025, 3, 1), 90),
        ], 2025)
        self.assertEqual(set(volumes['a']), {1, 2, 3})
        self.assertAlmostEqual(sum(volumes['a'].values()), 90 * 60 / 90, places=3)


class CompletionTests(TestCase):
    def test_un_mois_absent_prend_la_valeur_de_l_annee_precedente(self):
        volumes = {'a': {1: 5.0, 3: 5.0}}
        prec = {'a': {1: 9.0, 2: 7.0, 3: 9.0}}
        compl, jours, completes = completer_avec_annee_precedente(
            volumes, {'a': 62}, prec, 2025, {'a'}, aujourdhui=date(2026, 6, 1))
        self.assertEqual(compl['a'][2], 7.0)
        self.assertEqual(compl['a'][1], 5.0)          # mois présent : jamais remplacé
        self.assertEqual(completes['a'], [2])
        self.assertEqual(jours['a'], 62 + 28)
        self.assertNotIn(2, volumes['a'])             # l'entrée d'origine n'est pas modifiée

    def test_les_mois_a_venir_de_l_annee_en_cours_ne_sont_pas_completes(self):
        compl, _, completes = completer_avec_annee_precedente(
            {'a': {1: 5.0}}, {'a': 31}, {'a': {1: 9, 2: 9, 8: 9}}, 2026, {'a'}, aujourdhui=date(2026, 3, 10))
        self.assertEqual(completes['a'], [2])
        self.assertNotIn(8, compl['a'])

    def test_sans_donnee_l_annee_precedente_rien_ne_change(self):
        compl, jours, completes = completer_avec_annee_precedente(
            {'a': {1: 5.0}}, {'a': 31}, {}, 2025, {'a'}, aujourdhui=date(2026, 6, 1))
        self.assertEqual(compl['a'], {1: 5.0})
        self.assertEqual(completes, {})
        self.assertEqual(jours['a'], 31)

    def test_un_point_sans_aucun_mois_cette_annee_est_complete_entierement(self):
        compl, _, completes = completer_avec_annee_precedente(
            {}, {}, {'b': {4: 3.0, 5: 3.0}}, 2025, {'b'}, aujourdhui=date(2026, 6, 1))
        self.assertEqual(compl['b'], {4: 3.0, 5: 3.0})
        self.assertEqual(completes['b'], [4, 5])
