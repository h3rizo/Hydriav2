from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.core import views_widget as v


class CollecteAnnuelleWidgetTests(TestCase):
    """Tuiles « année en cours » du widget Stats (forfait et volume) et estimation des mois restants."""

    @classmethod
    def setUpTestData(cls):
        from apps.billing.models import PaiementForfaitaire, PointEau, Releve, TypePointEau
        from apps.organization.models import Ouvrage, TypeOuvrage

        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzPMH')
        cls.ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzCollecte', type_ouvrage=type_ouvrage)
        borne = TypePointEau.objects.create(nom_type='ZzBorne')
        cls.point = PointEau.objects.create(ouvrage=cls.ouvrage, type_point_eau=borne, datebranchement=timezone.now())

        def releve(jour, montant, pointe=False):
            return Releve(
                point_eau=cls.point, abonne='Zz', datereleve=jour, ancienindex=0, nouvelindex=1,
                consommation=1, montant=Decimal(montant), statut='valide',
                numeroDiameX='12' if pointe else None, baseDiameX='B1' if pointe else None,
            )

        Releve.objects.bulk_create([
            # Facture de décembre (relevé de novembre) des années précédentes : moyenne 400 000.
            releve(date(2024, 11, 10), 300000),
            releve(date(2025, 11, 10), 500000),
            # Relevé de novembre 2026 déjà saisi (facture de décembre) : plus petit que l'estimation.
            releve(date(2026, 11, 10), 50000),
            # Factures de l'année (janvier à novembre 2026) : 100 000 pointés + 60 000 non pointés.
            releve(date(2025, 12, 10), 100000, pointe=True),
            releve(date(2026, 10, 10), 60000),
        ])

        def forfait(jour, montant, pointe=False):
            return PaiementForfaitaire(
                point_eau=cls.point, date_facture=jour, quantite=1, prix_unitaire=Decimal(montant),
                montant=Decimal(montant), numeroDiameX='7' if pointe else None, baseDiameX='B1' if pointe else None,
            )

        PaiementForfaitaire.objects.bulk_create([
            forfait(date(2026, 3, 1), 30000, pointe=True),
            forfait(date(2026, 11, 1), 15000),
            forfait(date(2026, 12, 1), 20000),  # mois non échu : hors prévu
            forfait(date(2027, 1, 1), 40000),  # année suivante : ignoré
        ])

    def data(self):
        return {
            'ouvrage_ids': [self.ouvrage.id],
            'debut_mois_courant': date(2026, 11, 1),
            'periodes_coupure': {},
            'diamex_748411_non_pointes_ids': [],
            'diamex_707401_non_pointes_ids': [],
        }

    def test_estimation_des_mois_restants_par_les_annees_precedentes(self):
        estimation = v._estimation_volumes_mois_futurs([self.ouvrage.id], date(2026, 11, 1))
        self.assertEqual(estimation['montant'], 400000.0)
        self.assertEqual((estimation['ouvrages'], estimation['points_eau']), (1, 1))

    def test_rien_a_estimer_en_decembre(self):
        self.assertEqual(v._estimation_volumes_mois_futurs([self.ouvrage.id], date(2026, 12, 1))['montant'], 0.0)

    def test_collecte_annuelle(self):
        stats = v._collecte_annuelle(self.data())
        self.assertEqual(stats['annee_courante'], 2026)
        self.assertEqual(stats['forfaits_annee_prevu'], 45000.0)
        self.assertEqual(stats['forfaits_annee_collecte'], 30000.0)
        self.assertEqual(stats['forfaits_annee_collecte_points_eau'], 1)
        self.assertEqual(stats['volumes_annee_facture'], 160000.0)
        self.assertEqual(stats['volumes_annee_a_facturer'], 400000.0)
        self.assertEqual(stats['volumes_annee_prevu'], 560000.0)
        self.assertEqual(stats['volumes_annee_collecte'], 100000.0)


class EstimationMoisFutursTests(SimpleTestCase):
    def test_part_du_mois_appliquee_au_facture_de_l_annee(self):
        # 2025 complete : chaque mois de facture janvier -> novembre = 10 (110), decembre (releve de novembre) = 22 : part 0,2.
        totaux = {(2024, 12): 10.0}
        totaux.update({(2025, m): 10.0 for m in range(1, 11)})
        totaux[(2025, 11)] = 22.0
        # 2026 : 20 par mois de facture (releves de decembre 2025 a octobre 2026) => 220 ; 2025-12 vaut deja 10, on le remplace.
        totaux.update({(2025, 12): 20.0})
        totaux.update({(2026, m): 20.0 for m in range(1, 11)})
        estimations, annees = v._estimer_mois_futurs(totaux, 2026, 11)
        self.assertEqual(annees, {2025})
        self.assertAlmostEqual(estimations[12], 220 * 22 / 110)

    def test_repli_moyenne_simple_et_reel_deja_saisi(self):
        totaux = {(2024, 11): 300.0, (2025, 11): 500.0, (2026, 11): 450.0}
        estimations, _ = v._estimer_mois_futurs(totaux, 2026, 11)
        self.assertEqual(estimations, {12: 450.0})

    def test_seules_les_trois_dernieres_annees_comptent(self):
        totaux = {(an, 11): 100.0 * (an - 2019) for an in range(2020, 2026)}
        estimations, annees = v._estimer_mois_futurs(totaux, 2026, 11)
        self.assertEqual(annees, {2023, 2024, 2025})
        self.assertAlmostEqual(estimations[12], (400 + 500 + 600) / 3)
