from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from apps.accounting import pointage_ecritures as pe
from apps.accounting.pointage_multi import PointageMultiError, depointer_releves, pointer_releve_multi

D = Decimal


class PointageReleveMultiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from apps.billing.models import PointEau, TypePointEau
        from apps.organization.models import Ouvrage, TypeOuvrage

        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='PMH')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzMulti', type_ouvrage=type_ouvrage)
        bf, _ = TypePointEau.objects.get_or_create(nom_type='BF')
        cls.point = PointEau.objects.create(ouvrage=ouvrage, type_point_eau=bf, idxls='7', nomabonne='Borne',
                                            datebranchement=timezone.now())

    def releve(self, montant=50000):
        from apps.billing.models import Releve
        return Releve.objects.create(
            point_eau=self.point, abonne='x', datereleve=date(2026, 1, 1), ancienindex=0, nouvelindex=1,
            consommation=1, statut='impaye', montant=montant)

    def entry(self, id_access, montant, day=date(2026, 2, 1), compte='707401', prog='P'):
        from apps.accounting.models import BaseDiameX
        return BaseDiameX.objects.create(
            id_access=id_access, fichier_source='t.accdb', date_m=day, date_rec=day, description='x',
            montant_in=montant, montant_out=0, compte_code=compte, prog=prog)

    def test_deux_versements_pointent_le_releve(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 20000)
        pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])
        r.refresh_from_db()
        self.assertTrue(r.est_paye)
        self.assertEqual(r.lignes_pointage.count(), 2)
        self.assertEqual(r.lignes_pointage.filter(est_principale=True).count(), 1)

    def test_principale_est_la_plus_grosse_part_puis_la_plus_ancienne(self):
        from apps.billing.models_pointage_ligne import choisir_ecriture_principale as choisir
        a = {'numero': '1', 'base': 'P', 'montant': D(20000), 'date': date(2026, 2, 5)}
        b = {'numero': '2', 'base': 'P', 'montant': D(30000), 'date': date(2026, 2, 9)}
        c = {'numero': '3', 'base': 'P', 'montant': D(30000), 'date': date(2026, 2, 7)}
        self.assertIs(choisir([a, b]), b)
        self.assertIs(choisir([a, b, c]), c)
        self.assertIs(choisir([{**a, 'montant': D(30000), 'date': None}, c]), c)

    def test_somme_differente_du_montant_refusee(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 20000)
        with self.assertRaises(PointageMultiError):
            pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(10000)}])
        r.refresh_from_db()
        self.assertFalse(r.est_paye)
        self.assertEqual(r.lignes_pointage.count(), 0)

    def test_part_superieure_au_disponible_refusee(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 10000)
        with self.assertRaises(PointageMultiError):
            pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])

    def test_releve_deja_pointe_refuse(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 20000)
        r.numeroDiameX, r.baseDiameX = '9', 'P'
        r.save()
        with self.assertRaises(PointageMultiError):
            pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])

    def test_totaux_par_ecriture_comptent_la_part_pas_le_releve_entier(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 20000)
        pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])
        entries = pe.attach_pointage([e1, e2])
        for entry in entries:
            self.assertEqual(entry.pointage['verdict'], 'ok', entry.pointage)
        detail = pe.pointage_detail(e2)
        self.assertEqual(detail['total'], 20000.0)
        self.assertTrue(detail['rows'][0]['partiel'])

    def test_capacite_partagee_avec_un_autre_releve(self):
        r1, r2 = self.releve(50000), self.releve(30000)
        e1, e2, e3 = self.entry(1, 30000), self.entry(2, 20000), self.entry(3, 30000)
        pointer_releve_multi(r1, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])
        # e1 est épuisée : r2 ne peut plus s'y rattacher
        with self.assertRaises(PointageMultiError):
            pointer_releve_multi(r2, [{'entry': e1, 'montant': D(10000)}, {'entry': e3, 'montant': D(20000)}])

    def test_depointage_supprime_les_lignes(self):
        r, e1, e2 = self.releve(), self.entry(1, 30000), self.entry(2, 20000)
        pointer_releve_multi(r, [{'entry': e1, 'montant': D(30000)}, {'entry': e2, 'montant': D(20000)}])
        depointer_releves([r])
        r.refresh_from_db()
        self.assertFalse(r.est_paye)
        self.assertEqual(r.lignes_pointage.count(), 0)
        self.assertEqual(pe.attach_pointage([e1])[0].pointage['verdict'], 'non_pointe')
