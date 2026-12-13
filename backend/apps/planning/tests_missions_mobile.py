"""API mobile des réparations en plusieurs missions (lot 3 ; lot 4 : objets métier)."""
import json
from datetime import date
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Employe
from apps.employees.models_evaluation import FichePoste
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.models_phases import PhaseActivite
from apps.planning.services_missions import creer_activite, objet_metier, parse_date_mg, valeur_id

MOD = 'apps.planning.views_preparation_tournee'


class MissionsMobileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent_mobile_missions', password='x')
        organisation = Organisation.objects.create(nom_organisation='Org missions mobile')
        base = Base.objects.create(nom_base='Base missions mobile', organisation=organisation)
        self.employe = Employe.objects.create(nom_employe='Agent Missions', nom='Agent', surnom='AGM',
                                              user=self.user, base=base)
        self.client.force_login(self.user)
        self.fiche = FichePoste.objects.create(tache='Extension réseau', description='-')
        self.fouille = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Fouille', ordre=1)
        self.essai = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Essai', ordre=2, est_finale=True)
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG mobile missions')
        self.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage mobile', type_ouvrage=type_ouvrage)
        self.racine = creer_activite(
            'reparations', jour_=date(2025, 1, 1), fiche=self.fiche, ouvrage_id=self.ouvrage.id,
            employe=self.employe, phase=self.fouille, statut='en_cours', est_validee_=False)
        fiches = FichePoste.objects.filter(id=self.fiche.id)
        self.patches = [
            mock.patch(f'{MOD}.get_mobile_repair_fiches_queryset', return_value=fiches),
            mock.patch(f'{MOD}.get_repair_fiches_queryset', return_value=fiches),
            mock.patch(f'{MOD}._get_scoped_ouvrage_ids_for_request', return_value=(None, [self.ouvrage.id])),
            mock.patch(f'{MOD}._mobile_employes_queryset', return_value=Employe.objects.all()),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def _enregistrer(self, **extra):
        body = {'employe_id': str(self.employe.id), 'fiche_poste_id': str(self.fiche.id),
                'ouvrage_id': str(self.ouvrage.id), 'date': '2025-01-08', **extra}
        return self.client.post(reverse('planning:api_enregistrer_reparation_mobile'), json.dumps(body),
                                content_type='application/json')

    def test_creer_une_mission_suivante(self):
        r = self._enregistrer(reparation_parente_id=str(self.racine.id), phase_id=str(self.essai.id))
        self.assertEqual(r.status_code, 200, r.content)
        mission = objet_metier(r.json()['id'])
        self.assertEqual(r.json()['reparation_parente_id'], str(self.racine.id))
        self.assertEqual(valeur_id(mission, 'activite_parente'), self.racine.id)
        self.assertEqual(mission.phase_id, self.essai.id)
        self.assertEqual(valeur_id(mission, 'employe'), self.employe.id)

    def test_mission_suivante_sans_phase_refusee(self):
        r = self._enregistrer(reparation_parente_id=str(self.racine.id))
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()['success'])

    def test_parente_hors_perimetre_refusee(self):
        r = self._enregistrer(reparation_parente_id='7c1e7c1e-0000-4000-8000-000000000001',
                              phase_id=str(self.essai.id))
        self.assertEqual(r.status_code, 404)

    def test_modifier_la_phase_d_une_reparation(self):
        r = self._enregistrer(id=str(self.racine.id), phase_id=str(self.essai.id))
        self.assertEqual(r.status_code, 200, r.content)
        self.racine.refresh_from_db()
        self.assertEqual(self.racine.phase_id, self.essai.id)

    def test_phase_d_une_autre_activite_refusee(self):
        autre = FichePoste.objects.create(tache='Autre', description='-')
        phase_autre = PhaseActivite.objects.create(fiche_poste=autre, nom='X')
        r = self._enregistrer(id=str(self.racine.id), phase_id=str(phase_autre.id))
        self.assertEqual(r.status_code, 400)

    def test_serialisation_des_reparations(self):
        from django.test import RequestFactory
        from apps.planning.views_preparation_tournee import _serialiser_reparations
        creer_activite('reparations', jour_=date(2025, 1, 8), fiche=self.fiche, ouvrage_id=self.ouvrage.id,
                       parente_id=self.racine.id, phase=self.essai)
        request = RequestFactory().get('/')
        request.user = self.user
        with mock.patch(f'{MOD}._get_scoped_ouvrage_ids', return_value=[self.ouvrage.id]), \
                mock.patch(f'{MOD}.get_user_accessible_gestionnaire_ids', return_value=None):
            items = {i['id']: i for i in _serialiser_reparations(request, parse_date_mg('2025-01-10').date())}
        racine = items[str(self.racine.id)]
        self.assertTrue(racine['reparation_a_phases'])
        self.assertEqual([m['phase_nom'] for m in racine['missions']], ['Fouille', 'Essai'])
        suivante = next(i for i in items.values() if i['reparation_parente_id'] == str(self.racine.id))
        self.assertEqual(suivante['phase_nom'], 'Essai')
        self.assertTrue(suivante['phase_finale'])
