"""Refonte du planning, phase 2 : contrôles de chevauchement de la table occupation (D1)."""
import uuid
from datetime import datetime, timedelta

import pytz
from django.db import IntegrityError, transaction
from django.db.backends.postgresql.psycopg_any import DateTimeTZRange
from django.test import TestCase

from apps.employees.models import Employe
from apps.employees.models_evaluation import FichePoste
from apps.organization.models import Base, Organisation
from apps.planning.models import Occupation

TZ = pytz.timezone('Indian/Antananarivo')


def jour(y, m, d, h_debut=0, h_fin=24):
    debut = TZ.localize(datetime(y, m, d)) + timedelta(hours=h_debut)
    return DateTimeTZRange(debut, TZ.localize(datetime(y, m, d)) + timedelta(hours=h_fin), '[)')


class OccupationChevauchementTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Occupation',
                                   organisation=Organisation.objects.create(nom_organisation='Org Occupation'))
        self.agent = Employe.objects.create(nom_employe='Agent Occupation', nom='Occupation', surnom='OCC', base=base)
        self.autre = Employe.objects.create(nom_employe='Autre Agent', nom='Autre', surnom='AUT', base=base)

    def occ(self, nature, periode, employe=None, type_activite=None):
        return Occupation.objects.create(
            employe=employe or self.agent, periode=periode, nature=nature,
            type_activite=type_activite or ('conge' if nature == 'absence' else 'reparation'),
            source_table='test', source_id=uuid.uuid4())

    def assertRefuse(self, nature, periode, **kw):
        with self.assertRaises(IntegrityError) as ctx, transaction.atomic():
            self.occ(nature, periode, **kw)
        return str(ctx.exception)

    def test_deux_absences_le_meme_jour_refusees(self):
        self.occ('absence', jour(2025, 1, 1))
        msg = self.assertRefuse('absence', jour(2025, 1, 1))
        self.assertIn('Chevauchement interdit', msg)

    def test_absence_puis_travail_refuse(self):
        self.occ('absence', jour(2025, 1, 1))
        self.assertRefuse('travail', jour(2025, 1, 1))

    def test_travail_puis_absence_refuse(self):
        self.occ('travail', jour(2025, 1, 1))
        self.assertRefuse('absence', jour(2025, 1, 1))

    def test_deux_travaux_le_meme_jour_autorises(self):
        self.occ('travail', jour(2025, 1, 1))
        self.occ('travail', jour(2025, 1, 1), type_activite='recouvrement')
        self.assertEqual(Occupation.objects.filter(employe=self.agent).count(), 2)

    def test_jours_consecutifs_autorises(self):
        # Bornes [début, fin) : le 1er janvier finit à minuit, le 2 commence à minuit (21 h UTC la veille).
        self.occ('absence', jour(2025, 1, 1))
        self.occ('absence', jour(2025, 1, 2))
        self.occ('travail', jour(2024, 12, 31))

    def test_demi_journees_autorisees(self):
        self.occ('absence', jour(2025, 3, 3, 0, 12), type_activite='permission')
        self.occ('travail', jour(2025, 3, 3, 12, 24))

    def test_autre_employe_non_concerne(self):
        self.occ('absence', jour(2025, 1, 1))
        self.occ('travail', jour(2025, 1, 1), employe=self.autre)

    def test_deplacement_sur_une_absence_refuse(self):
        self.occ('absence', jour(2025, 1, 1))
        travail = self.occ('travail', jour(2025, 1, 2))
        travail.periode = jour(2025, 1, 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            travail.save()

    def test_meme_source_meme_employe_unique(self):
        o = self.occ('travail', jour(2025, 1, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Occupation.objects.create(employe=self.agent, periode=jour(2025, 2, 1), nature='travail',
                                      type_activite='reparation', source_table='test', source_id=o.source_id)

    def test_nature_invalide_refusee(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.occ('vacances', jour(2025, 1, 1))


class FichePosteCategorieTests(TestCase):
    def test_nature_occupation(self):
        f = FichePoste(tache='Repos', description='', categorie_activite='absence')
        self.assertEqual(f.nature_occupation, 'absence')
        f.categorie_activite = 'suivi_ouvrage'
        self.assertEqual(f.nature_occupation, 'travail')
        f.categorie_activite = ''
        self.assertEqual(f.nature_occupation, '')
