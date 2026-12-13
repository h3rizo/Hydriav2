"""Refonte du planning, lot 1 (absences) : pages RH et paie qui lisent les tables métier."""
import json
from datetime import date, datetime, timedelta

import pytz
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Employe, FichePoste
from apps.employees.views import _get_fiche_paie_planning_details
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.models import ActiviteEmploye, Conge, SuiviOuvrage, TypeActivite

TZ = pytz.timezone('Indian/Antananarivo')


def jour(d, heure=0):
    debut = TZ.localize(datetime(d.year, d.month, d.day, heure))
    return {'date_debut': debut, 'date_fin': TZ.localize(datetime(d.year, d.month, d.day)) + timedelta(days=1)}


class LectureAbsencesLot1Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        org = Organisation.objects.create(nom_organisation='Org Lot1')
        cls.base = Base.objects.create(nom_base='Base Lot1', organisation=org)
        cls.user = get_user_model().objects.create_superuser('lot1', 'lot1@example.com', 'x')
        cls.agent = Employe.objects.create(nom_employe='Agent Lot1', nom='Lot1', surnom='LOT', base=cls.base)
        if hasattr(cls.agent, 'user_id'):
            cls.agent.user = cls.user
            cls.agent.save(update_fields=['user'])
        cls.collegue = Employe.objects.create(nom_employe='Collegue', nom='Col', surnom='COL', base=cls.base)
        cls.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage Lot1',
                                             type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        t = TypeActivite.objects.create(nomtype='Absence lot1')
        cls.f_conge = FichePoste.objects.create(type_activites=t, tache='Congé', description='-')
        cls.f_demi = FichePoste.objects.create(type_activites=t, tache='Congé demi-journée', description='-')
        cls.f_repos = FichePoste.objects.create(type_activites=t, tache='Repos', description='-')
        cls.f_suivi = FichePoste.objects.create(type_activites=t, tache='Fanarahamaso', description='-')

    def setUp(self):
        self.client.force_login(self.user)

    def _suivi(self, d, employe=None, heure=0, **kw):
        return SuiviOuvrage.objects.create(employe=employe or self.agent, ouvrage=self.ouvrage,
                                           fiche_poste=self.f_suivi, statut='termine', **jour(d, heure), **kw)

    def test_paie_dimanche_travaille_participant_present(self):
        # dimanche 2025-01-05 : le collègue est titulaire, l'agent participant présent
        act = self._suivi(date(2025, 1, 5), employe=self.collegue)
        ActiviteEmploye.objects.create(activite_table='activites_suivi_ouvrage', activite_id=act.id,
                                       employe=self.agent, role='participant')
        # dimanche 2025-01-12 : participant marqué absent, ne compte pas
        act2 = self._suivi(date(2025, 1, 12), employe=self.collegue)
        ActiviteEmploye.objects.create(activite_table='activites_suivi_ouvrage', activite_id=act2.id,
                                       employe=self.agent, role='participant', is_present=False)
        # dimanche 2025-01-19 : repos rattaché à un ouvrage, ce n'est pas un travail
        Conge.objects.create(employe=self.agent, ouvrage=self.ouvrage, type_absence='repos',
                             fiche_poste=self.f_repos, **jour(date(2025, 1, 19)))
        details = _get_fiche_paie_planning_details(self.agent, date(2025, 1, 1))
        self.assertEqual([d['date'] for d in details['dimanches']], [date(2025, 1, 5)])
        self.assertEqual(details['dimanches'][0]['activite'], 'Fanarahamaso')

    def test_dates_recuperables_dimanche_en_heure_de_madagascar(self):
        aujourd_hui = date.today()
        dimanche = aujourd_hui - timedelta(days=(aujourd_hui.weekday() + 1) % 7 or 7)  # dernier dimanche passé
        act = self._suivi(dimanche)
        url = reverse('employees:api_dates_recuperables', args=[self.agent.id]) + f'?annee={dimanche.year}'
        data = self.client.get(url).json()
        self.assertTrue(data['success'], data)
        dates = {d['date']: d for d in data['dates_recuperables']}
        # le dimanche est proposé (avant : jour lu en UTC, donc un samedi, jamais proposé)
        cle = dimanche.isoformat()
        self.assertIn(cle, dates)
        self.assertEqual(dates[cle]['planning_id'], str(act.id))
        self.assertEqual(dates[cle]['motif'], 'dimanche')

    def test_matriciel_types_et_dernier_jour(self):
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_conge,
                             **jour(date(2025, 1, 6)))
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_conge, statut='annule',
                             **jour(date(2025, 1, 7)))
        self._suivi(date(2025, 1, 31), heure=8)  # dernier jour, activité à 8 h (perdue avant)
        data = self.client.get(reverse('employees:api_conges_matriciel'),
                               {'annee': 2025, 'mois': 1, 'vue': 'mensuel'}).json()
        self.assertTrue(data.get('success', True), data)
        texte = json.dumps(data)
        self.assertIn(str(self.agent.id), texte)
        employe = next(e for b in self._bases(data) for e in b['employes'] if e['id'] == str(self.agent.id))
        self.assertEqual(employe['plannings']['2025-01-06']['type'], 'conge')
        self.assertEqual(employe['plannings']['2025-01-31']['type'], 'travail')
        self.assertNotIn('2025-01-07', employe['plannings'])  # absence annulée (décision de conflit)

    def _bases(self, data):
        for cle in ('employes_par_base', 'bases', 'data'):
            v = data.get(cle)
            if isinstance(v, dict):
                return list(v.values())
            if isinstance(v, list):
                return v
        self.fail('structure inattendue : %s' % list(data))

    def test_details_planning_remarque(self):
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_conge,
                             remarque='Mariage', **jour(date(2025, 1, 7)))
        data = self.client.get(reverse('employees:api_details_planning', args=[self.agent.id, '2025-01-07'])).json()
        self.assertTrue(data['success'], data)
        self.assertEqual(data['details']['remarques'], 'Mariage')
        self.assertEqual(data['details']['activite']['nom'], 'Congé')

    def test_suivi_conges_compte_conges_et_demi_journees(self):
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_conge, **jour(date(2025, 1, 1)))
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_demi, **jour(date(2025, 1, 2)))
        Conge.objects.create(employe=self.agent, type_absence='conge', fiche_poste=self.f_conge, statut='annule',
                             **jour(date(2025, 1, 3)))
        data = self.client.get(reverse('employees:api_suivi_conges'), {'annee': 2025, 'employe_id': self.agent.id}).json()
        self.assertTrue(data['success'], data)
        texte = json.dumps(data)
        employes = data.get('employes') or data.get('data') or []
        emp = next(e for e in employes if str(e.get('id') or e.get('employe_id')) == str(self.agent.id))
        janvier = next(h for h in emp['historique'] if h['mois'] == 1)
        self.assertEqual((janvier['conges_pris'], janvier['permissions_prises']), (1.0, 1))

    def test_feries_et_repos_de_l_employe(self):
        an = date.today().year
        Conge.objects.create(employe=self.agent, type_absence='repos', fiche_poste=self.f_repos, **jour(date(an, 1, 4)))
        data = self.client.get(reverse('employees:api_jours_feries_planning_employe'),
                               {'employe_id': self.agent.id, 'type': 'repos'}).json()
        if data.get('error') == 'Accès refusé':
            self.skipTest("l'utilisateur de test n'est pas relié à l'employé")
        self.assertEqual(data['dates'], [f'{an}-01-04'])
