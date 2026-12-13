"""Refonte du planning, phase 7a : les écrivains du module Absences passent par activites_conge."""
import json
from datetime import date
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Employe
from apps.employees.models_conges import DemandeConge, JourFerie
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteRegistre, Conge, HorsOuvrage
from apps.planning.services_absences import bornes_jour, inscrire_absences


class EcrivainsAbsencesTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Ecr',
                                   organisation=Organisation.objects.create(nom_organisation='Org Ecr'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AA', base=base)
        self.user = User.objects.create_superuser('admin_abs', 'a@example.invalid', 'x')
        self.client.force_login(self.user)

    def test_signal_conge_valide(self):
        d = DemandeConge.objects.create(employe=self.a, type_demande='conge', date_debut=date(2031, 1, 6),
                                        date_fin=date(2031, 1, 8), nb_jours_demandes=3, reliquat_conge_avant=30, reliquat_permission_avant=10, statut='brouillon')
        self.assertFalse(Conge.objects.exists())
        d.statut = 'validee_directeur'
        d.save()
        self.assertEqual(Conge.objects.filter(demande_conge=d, type_absence='conge').count(), 3)
        # registre commun : les lecteurs transverses voient les 3 jours
        self.assertEqual(ActiviteRegistre.objects.filter(employe=self.a).count(), 3)

    def test_populate_repos_weekly(self):
        with mock.patch('apps.planning.management.commands.populate_repos_weekly.est_salarie', return_value=True):
            call_command('populate_repos_weekly', start='2031-03-01', end='2031-03-09', stdout=StringIO())
            call_command('populate_repos_weekly', start='2031-03-01', end='2031-03-09', stdout=StringIO())
        self.assertEqual(Conge.objects.filter(employe=self.a, type_absence='repos').count(), 4)

    def test_populate_jours_feries_remplace_le_repos(self):
        jf, _ = JourFerie.objects.get_or_create(date=date(2031, 6, 26), defaults={'nom': 'Fete test'})
        inscrire_absences(self.a, date(2031, 6, 26), date(2031, 6, 26), 'repos')
        with mock.patch('apps.planning.management.commands.populate_jours_feries.est_salarie', return_value=True), \
                mock.patch('apps.planning.management.commands.populate_jours_feries.get_jours_feries',
                           return_value=[date(2031, 6, 26)]):
            call_command('populate_jours_feries', year=[2031], stdout=StringIO())
        ferie = Conge.objects.get(employe=self.a, type_absence='ferie')
        self.assertEqual(ferie.jour_ferie_id, jf.id)
        self.assertEqual(Conge.objects.get(employe=self.a, type_absence='repos').statut, 'annule')

    def test_matriciel_creation_modification_suppression(self):
        r = self.client.post(reverse('employees:api_creer_demande_conge_rapide'), json.dumps({
            'employe_id': str(self.a.id), 'date_debut': '2031-02-03', 'date_fin': '2031-02-04',
            'type_conge': 'conge', 'motif': 't'}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Conge.objects.filter(employe=self.a, type_absence='conge', est_validee=False).count(), 2)
        r = self.client.post(reverse('employees:api_modifier_conge_matriciel'), json.dumps({
            'employe_id': str(self.a.id), 'date_debut': '2031-02-03', 'date_fin': '2031-02-05',
            'type_conge': 'permission'}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(set(Conge.objects.filter(employe=self.a).values_list('type_absence', flat=True)), {'permission'})
        self.assertEqual(Conge.objects.filter(employe=self.a).count(), 3)
        r = self.client.post(reverse('employees:api_supprimer_conge_matriciel'), json.dumps({
            'employe_id': str(self.a.id), 'date': '2031-02-04'}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Conge.objects.filter(employe=self.a).count(), 2)
        self.assertEqual(ActiviteRegistre.objects.filter(employe=self.a).count(), 2)

    def test_matriciel_ne_couvre_pas_un_jour_travaille(self):
        debut, fin = bornes_jour(date(2031, 2, 10))
        HorsOuvrage.objects.create(employe=self.a, date_debut=debut, date_fin=fin)
        r = self.client.post(reverse('employees:api_creer_demande_conge_rapide'), json.dumps({
            'employe_id': str(self.a.id), 'date_debut': '2031-02-10', 'date_fin': '2031-02-11',
            'type_conge': 'conge', 'motif': 't'}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Conge.objects.filter(employe=self.a).count(), 1)

    def test_inscription_puis_annulation_d_une_demande(self):
        d = DemandeConge.objects.create(employe=self.a, type_demande='permission', date_debut=date(2031, 4, 4),
                                        date_fin=date(2031, 4, 7), nb_jours_demandes=2, reliquat_conge_avant=30, reliquat_permission_avant=10, statut='validee_directeur')
        r = self.client.post(reverse('employees:api_demande_conge_inscrire_planning', args=[d.id]))
        self.assertEqual(r.status_code, 200, r.content)
        # 4 avril 2031 = vendredi, 7 avril = lundi : jours ouvrés seulement
        self.assertEqual(Conge.objects.filter(demande_conge=d, type_absence='permission').count(), 2)
        r = self.client.post(reverse('employees:api_demande_conge_annuler', args=[d.id]), json.dumps({'motif_annulation': 'x'}),
                             content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Conge.objects.filter(demande_conge=d).exists())
