"""Refonte du planning, phase 7a : annulation d'un repos / jour férié (activites_conge)."""
from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Employe
from apps.employees.models_recuperations import Recuperation
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteRegistre, Conge
from apps.planning.services_absences import inscrire_absences


class AnnulationReposTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Ann',
                                   organisation=Organisation.objects.create(nom_organisation='Org Ann'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AA', base=base)
        self.client.force_login(User.objects.create_superuser('admin_ann', 'a@example.invalid', 'x'))

    def annuler(self, absence):
        from django.urls import NoReverseMatch
        try:
            url = reverse('planning:api_annuler_repos_ferie', args=[absence.id])
        except NoReverseMatch:
            url = reverse('api_annuler_repos_ferie', args=[absence.id])
        return self.client.post(url)

    def test_dimanche_cree_une_recuperation_au_bon_jour(self):
        # 2031-03-09 est un dimanche ; minuit Madagascar = samedi 21 h UTC
        c = inscrire_absences(self.a, date(2031, 3, 9), date(2031, 3, 9), 'repos').crees[0]
        r = self.annuler(c)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['recuperation_creee'])
        self.assertEqual(Recuperation.objects.get(employe=self.a).date_travail_exceptionnel, date(2031, 3, 9))
        self.assertFalse(Conge.objects.exists())
        self.assertFalse(ActiviteRegistre.objects.filter(id=c.id).exists())

    def test_samedi_sans_recuperation(self):
        c = inscrire_absences(self.a, date(2031, 3, 8), date(2031, 3, 8), 'repos').crees[0]
        r = self.annuler(c)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Recuperation.objects.exists())

    def test_conge_refuse(self):
        c = inscrire_absences(self.a, date(2031, 3, 10), date(2031, 3, 10), 'conge').crees[0]
        self.assertEqual(self.annuler(c).status_code, 400)
