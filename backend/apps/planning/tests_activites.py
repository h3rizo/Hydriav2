"""Refonte du planning, phase 3 : tables métier des activités."""
import uuid
from datetime import datetime, timedelta

import pytz
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.employees.models import Employe
from apps.employees.models_conges import JourFerie
from apps.organization.models import Base, Organisation
from apps.planning.models import (
    ActiviteEmploye, ChantierActivite, Conge, EntretienOuvrage, HorsOuvrage, Recouvrement,
    Rehabilitation, SuiviOuvrage,
)
from apps.planning.models_activites import TABLE_PAR_CATEGORIE, TABLES_ACTIVITES
from apps.planning.models_reparations import Reparation

TZ = pytz.timezone('Indian/Antananarivo')


def journee(y, m, d):
    debut = TZ.localize(datetime(y, m, d))
    return {'date_debut': debut, 'date_fin': debut + timedelta(days=1)}


class TablesActivitesTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Activites',
                                   organisation=Organisation.objects.create(nom_organisation='Org Activites'))
        self.agent = Employe.objects.create(nom_employe='Agent Activites', nom='Activites', surnom='ACT', base=base)

    def test_chaque_table_accepte_une_journee(self):
        # Plusieurs travaux le même jour sont autorisés (D1) ; l'absence est un autre jour.
        for modele in (SuiviOuvrage, ChantierActivite, Recouvrement, EntretienOuvrage, Rehabilitation, HorsOuvrage):
            modele.objects.create(employe=self.agent, statut='planifie', **journee(2025, 1, 1))
        Conge.objects.create(employe=self.agent, type_absence='repos', **journee(2025, 1, 4))
        self.assertEqual(SuiviOuvrage.objects.count(), 1)

    def test_id_impose_conserve(self):
        uid = uuid.uuid4()
        SuiviOuvrage.objects.create(id=uid, employe=self.agent, **journee(2025, 1, 1))
        self.assertTrue(SuiviOuvrage.objects.filter(id=uid).exists())

    def test_periode_inversee_refusee(self):
        p = journee(2025, 1, 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            HorsOuvrage.objects.create(employe=self.agent, date_debut=p['date_fin'], date_fin=p['date_debut'])

    def test_jour_ferie_seulement_pour_un_ferie(self):
        jf, _ = JourFerie.objects.get_or_create(date=datetime(2031, 1, 1).date(), defaults={'nom': 'Férié de test'})
        Conge.objects.create(employe=self.agent, type_absence='ferie', jour_ferie=jf, **journee(2031, 1, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Conge.objects.create(employe=self.agent, type_absence='repos', jour_ferie=jf, **journee(2031, 1, 2))

    def test_un_seul_titulaire_par_activite(self):
        act = SuiviOuvrage.objects.create(employe=self.agent, **journee(2025, 1, 1))
        autre = Employe.objects.create(nom_employe='Autre', nom='Autre', surnom='AUT', base=self.agent.base)
        # Le titulaire est inscrit automatiquement (trigger de la phase 4).
        self.assertTrue(ActiviteEmploye.objects.filter(activite_id=act.id, employe=self.agent, role='titulaire').exists())
        ActiviteEmploye.objects.create(activite_table='activites_suivi_ouvrage', activite_id=act.id,
                                       employe=autre, role='participant')
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiviteEmploye.objects.filter(employe=autre).update(role='titulaire')

    def test_reparation_historique_sans_ouvrage(self):
        r = Reparation.objects.create(statut='reportee', date_signalement=None, assigne_a=self.agent,
                                      date_debut_travaux=journee(2025, 1, 1)['date_debut'])
        self.assertIsNone(r.ouvrage_id)
        self.assertIsNone(r.delai_signalement_jours)
        self.assertEqual(r.get_statut_display(), 'Reportée')

    def test_chaque_categorie_a_sa_table(self):
        from apps.employees.models_evaluation import FichePoste
        categories = {c for c, _ in FichePoste.CATEGORIE_ACTIVITE_CHOICES}
        self.assertEqual(categories, set(TABLE_PAR_CATEGORIE))
        self.assertEqual(set(TABLE_PAR_CATEGORIE.values()), {t for t, _ in TABLES_ACTIVITES})
