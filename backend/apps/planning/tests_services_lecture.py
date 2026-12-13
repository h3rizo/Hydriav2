"""Refonte du planning, lot 0 : service de lecture des activités (services_lecture.py)."""
from datetime import date, datetime, timedelta

import pytz
from django.test import TestCase

from apps.employees.models import Employe
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteEmploye, Conge, HorsOuvrage, Reparation, SuiviOuvrage
from apps.planning import services_lecture as lecture

TZ = pytz.timezone('Indian/Antananarivo')


def journee(y, m, d):
    debut = TZ.localize(datetime(y, m, d))
    return debut, debut + timedelta(days=1)


class ServiceLectureTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Lecture',
                                   organisation=Organisation.objects.create(nom_organisation='Org Lecture'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AAA', base=base)
        self.b = Employe.objects.create(nom_employe='Agent B', nom='B', surnom='BBB', base=base)
        d, f = journee(2025, 1, 1)  # jour qui change en UTC (minuit Madagascar = 21 h UTC la veille)
        self.suivi = SuiviOuvrage.objects.create(employe=self.a, date_debut=d, date_fin=f, statut='planifie')
        d2, f2 = journee(2025, 1, 2)
        self.rep = Reparation.objects.create(assigne_a=self.a, date_debut_travaux=d2, date_fin_travaux=f2,
                                             date_prevue=date(2025, 1, 2), statut='validee', titre='Pompe')
        d3, f3 = journee(2025, 1, 3)
        self.conge = Conge.objects.create(employe=self.b, date_debut=d3, date_fin=f3, type_absence='repos')
        self.hors = HorsOuvrage.objects.create(employe=self.b, date_debut=d, date_fin=f, statut='annule')

    def test_champ_reparation(self):
        self.assertEqual(lecture.champ('reparations', 'date_debut'), 'date_debut_travaux')
        self.assertEqual(lecture.champ('reparations', 'employe'), 'assigne_a')
        self.assertEqual(lecture.champ('activites_conge', 'date_debut'), 'date_debut')

    def test_jour_inclus_en_heure_de_madagascar(self):
        ids = {l.id for l in lecture.activites(debut=date(2025, 1, 1), fin=date(2025, 1, 1))}
        self.assertEqual(ids, {self.suivi.id, self.hors.id})
        self.assertEqual(lecture.activites(debut=date(2025, 1, 1), fin=date(2025, 1, 1))[0].jour, date(2025, 1, 1))

    def test_toutes_tables_triees_et_forme_commune(self):
        lignes = lecture.activites(employe=self.a)
        self.assertEqual([l.id for l in lignes], [self.suivi.id, self.rep.id])
        rep = lignes[1]
        self.assertEqual((rep.table, rep.categorie, rep.statut, rep.employe_id, rep.jour),
                         ('reparations', 'reparation', 'termine', self.a.id, date(2025, 1, 2)))
        self.assertEqual(rep.objet.statut, 'validee')

    def test_participant_et_presence(self):
        ActiviteEmploye.objects.create(activite_table='reparations', activite_id=self.rep.id, employe=self.b,
                                       role='participant', is_present=False)
        self.assertIn(self.rep.id, {l.id for l in lecture.activites(employe=self.b)})
        self.assertNotIn(self.rep.id, {l.id for l in lecture.activites(employe=self.b, presents_seulement=True)})
        self.assertNotIn(self.rep.id, {l.id for l in lecture.activites(employe=self.b, participants=False)})

    def test_employes_titulaire_en_premier(self):
        ActiviteEmploye.objects.create(activite_table='reparations', activite_id=self.rep.id, employe=self.b,
                                       role='participant')
        lignes = lecture.activites(tables=['reparations'], avec_employes=True)
        self.assertEqual([(ae.employe_id, ae.role) for ae in lignes[0].employes],
                         [(self.a.id, 'titulaire'), (self.b.id, 'participant')])

    def test_exclure_annulees_et_absences(self):
        ids = {l.id for l in lecture.activites(exclure_annulees=True)}
        self.assertNotIn(self.hors.id, ids)
        absences = [l for l in lecture.activites() if l.est_absence]
        self.assertEqual([l.id for l in absences], [self.conge.id])

    def test_requete_pour_agregats(self):
        qs = lecture.requete('reparations', debut=date(2025, 1, 1), fin=date(2025, 1, 31), employe=[self.a])
        self.assertEqual(qs.count(), 1)

    def test_activite_par_identifiant(self):
        self.assertEqual(lecture.activite(self.rep.id), self.rep)
        self.assertIsInstance(lecture.activite(self.conge.id), Conge)
        self.assertIsNone(lecture.table_de('00000000-0000-0000-0000-000000000000'))
