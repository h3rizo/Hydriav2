"""Refonte du planning, phase 7a : service des absences (table activites_conge)."""
from datetime import date

from django.test import TestCase

from apps.employees.models import Employe
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteEmploye, Conge, HorsOuvrage
from apps.planning.services_absences import bornes_jour, inscrire_absences, retirer_absences


class ServiceAbsencesTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Abs',
                                   organisation=Organisation.objects.create(nom_organisation='Org Abs'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AA', base=base)
        self.b = Employe.objects.create(nom_employe='Agent B', nom='B', surnom='BB', base=base)

    def test_une_ligne_par_jour_minuit_madagascar(self):
        res = inscrire_absences(self.a, date(2025, 1, 1), date(2025, 1, 3), 'conge', fiche_poste=None,
                                type_activite=None)
        self.assertEqual(res.nb_crees, 3)
        premier = Conge.objects.order_by('date_debut').first()
        self.assertEqual(premier.date_debut, bornes_jour(date(2025, 1, 1))[0])
        self.assertEqual(premier.date_debut.isoformat(), '2024-12-31T21:00:00+00:00')

    def test_jour_occupe_laisse_tel_quel(self):
        debut, fin = bornes_jour(date(2025, 2, 4))
        HorsOuvrage.objects.create(employe=self.a, date_debut=debut, date_fin=fin)
        res = inscrire_absences(self.a, date(2025, 2, 3), date(2025, 2, 5), 'repos')
        self.assertEqual(res.nb_crees, 2)
        self.assertEqual(res.deja_occupes, [date(2025, 2, 4)])

    def test_predicat_jours(self):
        res = inscrire_absences(self.a, date(2025, 3, 1), date(2025, 3, 9), 'repos',
                                jours=lambda j: j.weekday() >= 5)
        self.assertEqual(res.nb_crees, 4)

    def test_ferie_remplace_repos_et_conge(self):
        inscrire_absences(self.a, date(2025, 6, 26), date(2025, 6, 26), 'repos')
        inscrire_absences(self.b, date(2025, 6, 26), date(2025, 6, 26), 'conge')
        for e in (self.a, self.b):
            res = inscrire_absences(e, date(2025, 6, 26), date(2025, 6, 26), 'ferie')
            self.assertEqual((res.nb_crees, len(res.remplacees)), (1, 1))
        self.assertEqual(Conge.objects.filter(statut='annule').count(), 2)
        self.assertIn('sans récupération', Conge.objects.filter(type_absence='repos').get().remarque)

    def test_ferie_ne_remplace_pas_un_travail(self):
        debut, fin = bornes_jour(date(2025, 6, 26))
        HorsOuvrage.objects.create(employe=self.a, date_debut=debut, date_fin=fin)
        res = inscrire_absences(self.a, date(2025, 6, 26), date(2025, 6, 26), 'ferie')
        self.assertEqual((res.nb_crees, res.deja_occupes), (0, [date(2025, 6, 26)]))

    def test_retirer(self):
        inscrire_absences(self.a, date(2025, 4, 1), date(2025, 4, 4), 'conge')
        inscrire_absences(self.a, date(2025, 4, 5), date(2025, 4, 6), 'repos')
        self.assertEqual(retirer_absences(self.a, date(2025, 4, 1), date(2025, 4, 6), types=['conge']), 4)
        self.assertEqual(set(Conge.objects.values_list('type_absence', flat=True)), {'repos'})
        # le jour libéré peut recevoir une autre absence
        self.assertEqual(inscrire_absences(self.a, date(2025, 4, 2), date(2025, 4, 2), 'permission').nb_crees, 1)

    def test_retirer_participant_d_un_ferie_partage(self):
        f = inscrire_absences(self.a, date(2025, 5, 1), date(2025, 5, 1), 'ferie').crees[0]
        ActiviteEmploye.objects.create(activite_table='activites_conge', activite_id=f.id, employe=self.b)
        self.assertEqual(retirer_absences(self.b, date(2025, 5, 1), date(2025, 5, 1)), 1)
        self.assertTrue(Conge.objects.filter(id=f.id).exists())

