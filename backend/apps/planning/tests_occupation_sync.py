"""Refonte du planning, phase 4 : synchronisation activité -> activite_employe -> occupation."""
import uuid
from datetime import datetime, timedelta

import pytz
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from apps.employees.models import Employe
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteEmploye, Conge, HorsOuvrage, Occupation, SuiviOuvrage
from apps.planning.models_reparations import Reparation

TZ = pytz.timezone('Indian/Antananarivo')


def journee(y, m, d, jours=1):
    debut = TZ.localize(datetime(y, m, d))
    return {'date_debut': debut, 'date_fin': debut + timedelta(days=jours)}


class OccupationSynchronisationTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Sync',
                                   organisation=Organisation.objects.create(nom_organisation='Org Sync'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AA', base=base)
        self.b = Employe.objects.create(nom_employe='Agent B', nom='B', surnom='BB', base=base)

    def occupations(self, source_id):
        return Occupation.objects.filter(source_id=source_id)

    def test_titulaire_inscrit_et_occupation_creee(self):
        act = SuiviOuvrage.objects.create(employe=self.a, statut='planifie', **journee(2025, 2, 3))
        ae = ActiviteEmploye.objects.get(activite_id=act.id)
        self.assertEqual((ae.employe_id, ae.role, ae.activite_table), (self.a.id, 'titulaire', 'activites_suivi_ouvrage'))
        occ = self.occupations(act.id).get()
        self.assertEqual((occ.nature, occ.type_activite, occ.employe_id), ('travail', 'suivi_ouvrage', self.a.id))
        self.assertEqual(occ.periode.lower, act.date_debut)

    def test_participant_a_son_occupation(self):
        act = HorsOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        ActiviteEmploye.objects.create(activite_table='activites_hors_ouvrage', activite_id=act.id, employe=self.b)
        self.assertEqual(set(self.occupations(act.id).values_list('employe_id', flat=True)), {self.a.id, self.b.id})

    def test_absence_sur_un_jour_de_travail_refusee(self):
        SuiviOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Conge.objects.create(employe=self.a, type_absence='repos', **journee(2025, 2, 3))
        self.assertFalse(Conge.objects.exists())

    def test_participant_en_conge_refuse(self):
        Conge.objects.create(employe=self.b, type_absence='conge', **journee(2025, 2, 3))
        act = HorsOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiviteEmploye.objects.create(activite_table='activites_hors_ouvrage', activite_id=act.id, employe=self.b)

    def test_changement_de_dates_suivi(self):
        act = SuiviOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        p = journee(2025, 2, 5, jours=2)
        act.date_debut, act.date_fin = p['date_debut'], p['date_fin']
        act.save()
        occ = self.occupations(act.id).get()
        self.assertEqual((occ.periode.lower, occ.periode.upper), (p['date_debut'], p['date_fin']))

    def test_changement_de_titulaire(self):
        act = SuiviOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        act.employe = self.b
        act.save()
        self.assertEqual(list(self.occupations(act.id).values_list('employe_id', flat=True)), [self.b.id])
        self.assertEqual(ActiviteEmploye.objects.get(activite_id=act.id).employe_id, self.b.id)

    def test_annulation_libere_le_jour(self):
        act = SuiviOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        act.statut = 'annule'
        act.save()
        self.assertFalse(self.occupations(act.id).exists())
        Conge.objects.create(employe=self.a, type_absence='repos', **journee(2025, 2, 3))

    def test_participant_absent_libere_le_jour(self):
        act = HorsOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        ae = ActiviteEmploye.objects.create(activite_table='activites_hors_ouvrage', activite_id=act.id, employe=self.b)
        ae.is_present = False
        ae.save()
        self.assertEqual(list(self.occupations(act.id).values_list('employe_id', flat=True)), [self.a.id])

    def test_suppression_activite(self):
        act = HorsOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        ActiviteEmploye.objects.create(activite_table='activites_hors_ouvrage', activite_id=act.id, employe=self.b)
        act.delete()
        self.assertFalse(ActiviteEmploye.objects.filter(activite_id=act.id).exists())
        self.assertFalse(self.occupations(act.id).exists())

    def test_reparation_ouverte_occupe_une_journee(self):
        debut = journee(2025, 2, 3)['date_debut']
        rep = Reparation.objects.create(assigne_a=self.a, statut='en_cours', date_debut_travaux=debut)
        occ = self.occupations(rep.id).get()
        self.assertEqual(occ.periode.upper - occ.periode.lower, timedelta(days=1))
        rep.statut = 'annulee'
        rep.save()
        self.assertFalse(self.occupations(rep.id).exists())

    def test_reparation_sans_date_sans_occupation(self):
        rep = Reparation.objects.create(assigne_a=self.a, statut='signalee')
        self.assertTrue(ActiviteEmploye.objects.filter(activite_id=rep.id).exists())
        self.assertFalse(self.occupations(rep.id).exists())

    def test_resynchronisation_complete(self):
        act = SuiviOuvrage.objects.create(employe=self.a, **journee(2025, 2, 3))
        with connection.cursor() as c:
            c.execute("DELETE FROM occupation")
            c.execute("INSERT INTO occupation (id, employe_id, periode, nature, type_activite, source_table, "
                      "source_id, created_at, updated_at) VALUES (%s, %s, tstzrange(now(), now() + interval '1 hour'), "
                      "'travail', 'x', 'activites_hors_ouvrage', %s, now(), now())",
                      [str(uuid.uuid4()), str(self.b.id), str(uuid.uuid4())])
            c.execute("SELECT occupation_resynchroniser()")
            self.assertEqual(c.fetchone()[0], 1)
        self.assertEqual(Occupation.objects.get().source_id, act.id)
