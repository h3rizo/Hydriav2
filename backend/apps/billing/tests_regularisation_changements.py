"""Regularisation des anciens changements de compteur (commande + volume physique)."""
from datetime import date
from decimal import Decimal

from django.test import TestCase

from apps.billing.management.commands import regulariser_changements_compteur_historique as cmd
from apps.billing.models import ChangementCompteurAbonne, CompteurAbonne, PointEau, Releve


def releve(pe, jour, ancien, nouvel, non_facture=0.0, conso=None, facture=None):
    conso = (nouvel - ancien) if conso is None else conso
    return Releve.objects.create(
        point_eau=pe, abonne='Test', datereleve=jour, ancienindex=ancien, nouvelindex=nouvel,
        consommation=conso, volume_non_facture=non_facture,
        volume_facture=conso - non_facture if facture is None else facture,
    )


def ligne(r, retrait, initial, jour):
    return {'releve': r.id, 'ancien_numero': None, 'retrait': retrait, 'date_changement': jour,
            'nouveau_numero': None, 'initial': initial, 'motif': None}


class RegularisationTests(TestCase):
    def setUp(self):
        self.pe = PointEau.objects.create(idxls='38')
        releve(self.pe, date(2024, 3, 1), 1500, 1570)
        self.r1 = releve(self.pe, date(2024, 4, 1), 1570, 0.29, non_facture=-1616.94, conso=0.0, facture=1616.94)
        self.r2 = releve(self.pe, date(2026, 4, 23), 506.24, 1.0, conso=-505.24, facture=-505.24)

    def test_plan_et_volume_physique(self):
        plan, erreurs = cmd.planifier([ligne(self.r1, 1616.94, 0, '2024-04-01')])
        self.assertEqual(erreurs, [])
        self.assertEqual(plan[0]['volume_avant'] + plan[0]['volume_apres'], Decimal('47.23'))
        self.assertEqual(plan[0]['numero_av'], 'HIST-38-20240401-AV')

    def test_application_ne_touche_pas_a_la_facturation_puis_annulation(self):
        plan, _ = cmd.planifier([ligne(self.r1, 1616.94, 0, '2024-04-01')])
        journal = cmd.appliquer(plan)
        r1 = Releve.objects.get(pk=self.r1.pk)
        self.assertEqual(r1.origine_calcul, 'multi_compteur')
        self.assertAlmostEqual(r1.volume_physique, 47.23, places=2)
        self.assertEqual((r1.consommation, r1.volume_facture, r1.volume_non_facture), (0.0, 1616.94, -1616.94))
        self.assertEqual(CompteurAbonne.objects.count(), 2)
        self.pe.refresh_from_db()
        self.assertIsNone(self.pe.compteur_abonne_actuel)

        cmd.annuler(journal)
        r1 = Releve.objects.get(pk=self.r1.pk)
        self.assertEqual(r1.origine_calcul, 'legacy')
        self.assertIsNone(r1.compteur_abonne)
        self.assertEqual(CompteurAbonne.objects.count(), 0)
        self.assertEqual(ChangementCompteurAbonne.objects.count(), 0)

    def test_chaine_de_deux_changements_sur_le_meme_point(self):
        plan, erreurs = cmd.planifier([
            ligne(self.r2, 506.24, 1.0, '2026-04-23'),
            ligne(self.r1, 1616.94, 0, '2024-04-01'),
        ])
        self.assertEqual(erreurs, [])
        self.assertEqual([p['etiquette'][-10:] for p in plan], ['2024-04-01', '2026-04-23'])
        self.assertTrue(plan[1]['reutilise'])
        cmd.appliquer(plan)
        self.assertEqual(CompteurAbonne.objects.count(), 3)  # AV, AP (2024) reutilise comme ancien en 2026, AP (2026)
        self.assertEqual(Releve.objects.get(pk=self.r2.pk).volume_physique, 0)

    def test_idempotent_et_refus_des_valeurs_incoherentes(self):
        cmd.appliquer(cmd.planifier([ligne(self.r1, 1616.94, 0, '2024-04-01')])[0])
        _, erreurs = cmd.planifier([ligne(self.r1, 1616.94, 0, '2024-04-01')])
        self.assertTrue(any('deja' in e for e in erreurs))
        _, erreurs = cmd.planifier([ligne(self.r2, 400, 1.0, '2026-04-23')])  # retrait < ancien index
        self.assertTrue(any('index de retrait' in e for e in erreurs))


class AlignementVolumesTests(TestCase):
    def setUp(self):
        self.pe = PointEau.objects.create(idxls='38')
        releve(self.pe, date(2024, 3, 1), 1500, 1570)
        self.r1 = releve(self.pe, date(2024, 4, 1), 1570, 0.29, non_facture=-1616.94, conso=0.0, facture=1616.94)
        Releve.objects.filter(pk=self.r1.pk).update(montant=Decimal('119100'))
        cmd.appliquer(cmd.planifier([ligne(self.r1, 1616.94, 0, '2024-04-01')])[0])

    def test_alignement_corrige_les_volumes_sans_toucher_au_montant_puis_annulation(self):
        plan = cmd.planifier_alignement()
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]['apres'], (47.23, 0.0, 47.23))
        journal = cmd.appliquer_alignement(plan)
        r = Releve.objects.get(pk=self.r1.pk)
        self.assertEqual((round(r.consommation, 2), r.volume_non_facture, round(r.volume_facture, 2)), (47.23, 0.0, 47.23))
        self.assertEqual(r.montant, Decimal('119100.00'))
        self.assertEqual(cmd.planifier_alignement(), [])  # idempotent

        cmd.annuler_alignement(journal)
        r = Releve.objects.get(pk=self.r1.pk)
        self.assertEqual((r.consommation, r.volume_non_facture, round(r.volume_facture, 2)), (0.0, -1616.94, 1616.94))
