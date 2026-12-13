"""Refonte du planning : écritures des réparations dans leur table métier (lot 8 : plus d'aiguillage).

Remplace les anciens tests de l'aiguillage Planning -> tables métier : création par creer_activite,
participants dans activite_employe, suppression et déplacement de date par les API."""
from datetime import date, datetime
from unittest import mock

import pytz
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Employe
from apps.employees.models_evaluation import FichePoste
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.models import ActiviteEmploye, ActiviteRegistre, Designation, PlanningDetail, TypeDesignation
from apps.planning.models_reparations import Reparation
from apps.planning.services_missions import (
    affecter, creer_activite, definir_participants, enregistrer, priorite_suivi, statut_commun,
)

TZ = pytz.timezone('Indian/Antananarivo')


class ReparationsTableMetierTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Aig',
                                   organisation=Organisation.objects.create(nom_organisation='Org Aig'))
        self.a = Employe.objects.create(nom_employe='Agent A', nom='A', surnom='AA', base=base)
        self.b = Employe.objects.create(nom_employe='Agent B', nom='B', surnom='BB', base=base)
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Ouvrage Aig', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='Forage'))
        self.fiche_rep = FichePoste.objects.create(tache='Réparation pompe', categorie_activite='reparation')

    def reparation(self, jour, **kw):
        kw.setdefault('employe', self.a)
        return creer_activite('reparations', jour_=date(2031, 5, jour), fiche=self.fiche_rep,
                              ouvrage_id=self.ouvrage.id, **kw)

    def detail(self, rep):
        champ = [f.name for f in TypeDesignation._meta.fields if f.get_internal_type() == 'CharField'][0]
        des = Designation.objects.create(nom='Piece', type_designation=TypeDesignation.objects.create(**{champ: 'T'}))
        return PlanningDetail.objects.create(activite_id=rep.id, designation=des, quantity=1, pu=1, montant=1)

    def test_creation_validation_participants(self):
        rep = self.reparation(5, statut='en_cours', est_validee_=False, priorite_suivi_='critique')
        rep.refresh_from_db()
        self.assertEqual((rep.assigne_a_id, rep.statut, rep.priorite, rep.titre),
                         (self.a.id, 'en_cours', 'urgente', 'Réparation pompe'))
        self.assertEqual(rep.date_debut_travaux, TZ.localize(datetime(2031, 5, 5)))  # minuit Madagascar (D4)
        self.assertEqual(ActiviteRegistre.objects.get(id=rep.id).activite_table, 'reparations')
        enregistrer(rep, affecter(rep, est_validee=True, statut='termine', suite_a_donner='Termine'))
        rep.refresh_from_db()
        self.assertEqual((rep.statut, rep.est_validee, rep.suite_a_donner), ('validee', True, 'Termine'))
        self.assertEqual((statut_commun(rep), priorite_suivi(rep)), ('termine', 'critique'))
        definir_participants(rep, [self.b.id])
        self.assertTrue(ActiviteEmploye.objects.filter(activite_table='reparations', activite_id=rep.id,
                                                       employe=self.b, role='participant').exists())
        definir_participants(rep, [])
        self.assertFalse(ActiviteEmploye.objects.filter(activite_id=rep.id, role='participant').exists())

    def test_api_suppression_reparation(self):
        self.client.force_login(get_user_model().objects.create_superuser('admin_aig', 'a@example.invalid', 'x'))
        rep = self.reparation(9)
        self.detail(rep)
        r = self.client.post(reverse('planning:api_supprimer_reparation', args=[rep.id]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Reparation.objects.filter(id=rep.id).exists())
        self.assertFalse(ActiviteRegistre.objects.filter(id=rep.id).exists())

    def test_api_changement_de_date(self):
        self.client.force_login(get_user_model().objects.create_superuser('admin_aig2', 'a@example.invalid', 'x'))
        rep = self.reparation(10)
        with mock.patch('django.db.connection.commit'):  # la vue appelle commit() (interdit dans un test atomique)
            r = self.client.post(reverse('planning:update_date_api', args=[rep.id]), {'new_date': '2031-05-12'},
                                 content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        rep.refresh_from_db()
        self.assertEqual(rep.date_prevue.isoformat(), '2031-05-12')
        self.assertEqual(rep.date_debut_travaux, TZ.localize(datetime(2031, 5, 12)))
