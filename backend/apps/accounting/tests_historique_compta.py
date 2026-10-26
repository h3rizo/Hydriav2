from datetime import date, datetime
from decimal import Decimal

from django.test import SimpleTestCase

from apps.accounting.historique_compta import (
    classer_compte, cle_ouvrage, indices_colonnes, lire_ligne, normaliser,
)

ENTETES = ['N°', 'Date', 'Compte', 'Nom du compte', 'Libellé', 'Reste libellé', 'Débit',
           'Crédit', 'Client', 'N° ouvrage', 'N° pdo', 'Pointé', 'Date facture',
           'Année paiement usagers']


def ligne(**kw):
    base = {'N°': 10, 'Date': datetime(2021, 2, 3), 'Compte': 707401, 'Nom du compte': 'Vente eau',
            'Libellé': "Paiement facture d'eau", 'Reste libellé': None, 'Débit': 0,
            'Crédit': 1000, 'Client': 'Gestion Rehab Anjahambe', 'N° ouvrage': 563,
            'N° pdo': 2, 'Pointé': None, 'Date facture': None, 'Année paiement usagers': None}
    base.update(kw)
    return [base[h] for h in ENTETES]


class ClassificationTests(SimpleTestCase):
    def test_volume_par_site(self):
        self.assertEqual(classer_compte('707401'), ('volume', 'Vavatenina'))
        self.assertEqual(classer_compte(707402), ('volume', 'Fénérive'))
        self.assertEqual(classer_compte('707404'), ('volume', 'Fanainga'))

    def test_bp_exclut_748204(self):
        self.assertEqual(classer_compte('748201')[0], 'bp')
        self.assertEqual(classer_compte('748203')[0], 'bp')
        self.assertEqual(classer_compte('748204')[0], 'autre')

    def test_autres_comptes(self):
        for c in ('707101', '748411', '512004', ''):
            self.assertEqual(classer_compte(c)[0], 'autre')


class LectureLigneTests(SimpleTestCase):
    def setUp(self):
        self.idx = indices_colonnes(ENTETES)

    def test_ligne_normale(self):
        l, motif = lire_ligne(ligne(), self.idx, 5)
        self.assertIsNone(motif)
        self.assertEqual(l['famille'], 'volume')
        self.assertEqual(l['exercice'], 2021)
        self.assertEqual(l['credit'], Decimal('1000.00'))
        self.assertEqual(l['ancien_numero_ouvrage'], 563)

    def test_rejette_2025_et_apres(self):
        _, motif = lire_ligne(ligne(Date=datetime(2025, 1, 1)), self.idx, 5)
        self.assertEqual(motif, 'apres_2024')

    def test_ignore_report_a_nouveau(self):
        _, motif = lire_ligne(ligne(**{'Libellé': 'Report à nouveau 2023'}), self.idx, 5)
        self.assertEqual(motif, 'report_a_nouveau')

    def test_mois_facture_depuis_colonne_date_facture(self):
        l, _ = lire_ligne(ligne(**{'Date facture': datetime(2020, 9, 17)}), self.idx, 5)
        self.assertEqual(l['mois_facture'], date(2020, 9, 1))

    def test_colonne_obligatoire_manquante(self):
        with self.assertRaises(ValueError):
            indices_colonnes(['N°', 'Date'])


class NomsTests(SimpleTestCase):
    def test_normaliser_et_prefixe_gestion(self):
        self.assertEqual(normaliser('Fénérive  Est'), 'fenerive est')
        self.assertEqual(cle_ouvrage('Gestion Rehab Anjahambe'), cle_ouvrage('Anjahambe'))
        self.assertEqual(cle_ouvrage('Rehab Vohilengo AEPG'), cle_ouvrage('Vohilengo AEPG'))
