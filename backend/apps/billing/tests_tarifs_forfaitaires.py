import datetime
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from apps.billing.models import ConfigTarifForfaitaire, PointEau, TypePointEau
from apps.billing.tarifs_forfaitaires import (
    appliquer_tarifs_forfaitaires, champs_tarif_depuis_post, tarif_plein,
)


class TarifsForfaitairesTests(TestCase):
    def setUp(self):
        self.bf = TypePointEau.objects.create(nom_type='BF')
        self.bp = TypePointEau.objects.create(nom_type='BP')
        ConfigTarifForfaitaire.objects.create(
            type_point_eau=self.bf, tarif=Decimal('75000'), date_debut=datetime.date(2020, 1, 1))

    def _point(self, nom, **kw):
        kw.setdefault('type_point_eau', self.bf)
        return PointEau.objects.create(nomabonne=nom, **kw)

    def test_public_plein_tarif(self):
        pe = self._point('A', est_forfaitaire=True, typeabonne='public')
        pe.refresh_from_db()
        self.assertEqual(pe.pourcentage_tarif, Decimal('100.0000'))
        self.assertEqual(pe.tarifforfaitaire, 75000.0)

    def test_institutionnel_demi_tarif(self):
        pe = self._point('B', est_forfaitaire=True, typeabonne='institutionnel')
        pe.refresh_from_db()
        self.assertEqual(pe.pourcentage_tarif, Decimal('50.0000'))
        self.assertEqual(pe.tarifforfaitaire, 37500.0)

    def test_changement_de_type_abonne_recalcule(self):
        pe = self._point('C', est_forfaitaire=True, typeabonne='public')
        pe.typeabonne = 'institutionnel'
        pe.save(update_fields=['typeabonne'])
        pe.refresh_from_db()
        self.assertEqual(pe.tarifforfaitaire, 37500.0)

    def test_derogation_prioritaire_sur_la_regle(self):
        pe = self._point('C2', est_forfaitaire=True, typeabonne='public', pourcentage_derogatoire=Decimal('66.6667'))
        pe.refresh_from_db()
        self.assertEqual(pe.pourcentage_tarif, Decimal('66.6667'))
        self.assertEqual(pe.tarifforfaitaire, 50000.0)
        pe.pourcentage_derogatoire = None
        pe.save(update_fields=['pourcentage_derogatoire'])
        pe.refresh_from_db()
        self.assertEqual(pe.tarifforfaitaire, 75000.0)

    def test_derogation_conservee_au_recalcul_quotidien(self):
        pe = self._point('C3', est_forfaitaire=True, typeabonne='public', pourcentage_derogatoire=Decimal('50'))
        self._point('C4', est_forfaitaire=True, typeabonne='public')
        self.assertEqual(appliquer_tarifs_forfaitaires(), 0)
        pe.refresh_from_db()
        self.assertEqual((pe.pourcentage_tarif, pe.tarifforfaitaire), (Decimal('50.0000'), 37500.0))

    def test_derogation_depuis_post(self):
        from apps.billing.tarifs_forfaitaires import derogation_depuis_post
        self.assertEqual(derogation_depuis_post({'pourcentage_derogatoire': '66,67'}),
                         {'pourcentage_derogatoire': Decimal('66.6700')})
        self.assertEqual(derogation_depuis_post({'pourcentage_derogatoire': ''}), {'pourcentage_derogatoire': None})
        self.assertEqual(derogation_depuis_post({'pourcentage_derogatoire': 'abc'}), {})
        self.assertEqual(derogation_depuis_post({}), {})

    def test_non_forfaitaire_vide_montant_et_pourcentage(self):
        pe = self._point('D', est_forfaitaire=True, typeabonne='public')
        pe.est_forfaitaire = False
        pe.save(update_fields=['est_forfaitaire'])
        pe.refresh_from_db()
        self.assertFalse(pe.est_forfaitaire)
        self.assertIsNone(pe.tarifforfaitaire)
        self.assertIsNone(pe.pourcentage_tarif)

    def test_defaut_non_forfaitaire(self):
        pe = self._point('E', typeabonne='public')
        pe.refresh_from_db()
        self.assertFalse(pe.est_forfaitaire)
        self.assertIsNone(pe.tarifforfaitaire)

    def test_montant_ancien_code_deduit_la_case(self):
        pe = self._point('F', tarifforfaitaire=75000, typeabonne='public')
        pe.refresh_from_db()
        self.assertTrue(pe.est_forfaitaire)
        pe.tarifforfaitaire = None
        pe.save(update_fields=['tarifforfaitaire'])
        pe.refresh_from_db()
        self.assertFalse(pe.est_forfaitaire)

    def test_type_sans_tarif_plein_conserve_le_montant(self):
        pe = self._point('G', type_point_eau=self.bp, est_forfaitaire=True, tarifforfaitaire=1234)
        pe.refresh_from_db()
        self.assertEqual(pe.tarifforfaitaire, 1234.0)
        self.assertEqual(pe.pourcentage_tarif, Decimal('100.0000'))

    def test_changement_de_tarif_a_une_date(self):
        pe = self._point('H', est_forfaitaire=True, typeabonne='institutionnel')
        ancien = ConfigTarifForfaitaire.objects.get(type_point_eau=self.bf)
        ancien.date_fin = datetime.date(2026, 12, 31)
        ancien.save()
        ConfigTarifForfaitaire.objects.create(
            type_point_eau=self.bf, tarif=Decimal('90000'), date_debut=datetime.date(2027, 1, 1))
        pe.refresh_from_db()
        self.assertEqual(pe.tarifforfaitaire, 37500.0)  # le nouveau tarif n'est pas encore en vigueur
        self.assertEqual(tarif_plein(self.bf.pk, datetime.date(2027, 6, 1)), Decimal('90000.00'))
        self.assertEqual(appliquer_tarifs_forfaitaires(date=datetime.date(2027, 6, 1)), 1)
        pe.refresh_from_db()
        self.assertEqual(pe.tarifforfaitaire, 45000.0)
        self.assertEqual(pe.pourcentage_tarif, Decimal('50.0000'))

    def test_commande_dry_run(self):
        self._point('I', est_forfaitaire=True, typeabonne='public')
        call_command('appliquer_tarifs_forfaitaires', '--dry-run')

    def test_champs_depuis_post(self):
        self.assertEqual(champs_tarif_depuis_post({'est_forfaitaire': 'oui'}), {'est_forfaitaire': True})
        self.assertEqual(champs_tarif_depuis_post({'est_forfaitaire': 'non'}), {'est_forfaitaire': False})
        self.assertEqual(champs_tarif_depuis_post({'tarifforfaitaire': '75000'}), {'tarifforfaitaire': 75000.0})
        self.assertEqual(champs_tarif_depuis_post({'tarifforfaitaire': 'abc'}), {})


class HistoriqueTarifsTests(TestCase):
    """Les montants d'une année close restent calculés avec le tarif plein de cette année."""

    def setUp(self):
        from django.utils import timezone
        from apps.billing import tarifs_forfaitaires
        tarifs_forfaitaires._CACHE_PLEIN.clear()
        self.annee = timezone.localdate().year
        self.bf = TypePointEau.objects.create(nom_type='BF')
        ConfigTarifForfaitaire.objects.create(
            type_point_eau=self.bf, tarif=Decimal('75000'),
            date_debut=datetime.date(2020, 1, 1), date_fin=datetime.date(self.annee - 1, 12, 31))
        ConfigTarifForfaitaire.objects.create(
            type_point_eau=self.bf, tarif=Decimal('90000'), date_debut=datetime.date(self.annee, 1, 1))
        tarifs_forfaitaires._CACHE_PLEIN.clear()

    def test_annee_close_garde_l_ancien_tarif(self):
        from apps.billing.tarifs_forfaitaires import tarif_pour_annee
        pe = PointEau.objects.create(nomabonne='H', type_point_eau=self.bf, est_forfaitaire=True, typeabonne='institutionnel')
        self.assertEqual(tarif_pour_annee(pe, self.annee - 1), Decimal('37500.0'))
        self.assertEqual(tarif_pour_annee(pe, self.annee), Decimal('45000.0'))
        self.assertEqual(tarif_pour_annee(pe, None), Decimal('45000.0'))

    def test_repli_sans_pourcentage_ni_tarif_plein(self):
        from apps.billing.tarifs_forfaitaires import tarif_pour_annee
        bp = TypePointEau.objects.create(nom_type='BP')
        pe = PointEau.objects.create(nomabonne='I', type_point_eau=bp, tarifforfaitaire=1234)
        self.assertEqual(tarif_pour_annee(pe, self.annee - 3), Decimal('1234.0'))
        sans = PointEau.objects.create(nomabonne='J', type_point_eau=bp)
        self.assertEqual(tarif_pour_annee(sans, self.annee), Decimal('0.00'))

    def test_annee_avant_tout_tarif_replie_sur_le_montant_stocke(self):
        from apps.billing.tarifs_forfaitaires import tarif_pour_annee
        pe = PointEau.objects.create(nomabonne='K', type_point_eau=self.bf, est_forfaitaire=True, typeabonne='public')
        # 2019 : aucun tarif plein configuré -> montant actuellement stocké (90000)
        self.assertEqual(tarif_pour_annee(pe, 2019), Decimal('90000.0'))
