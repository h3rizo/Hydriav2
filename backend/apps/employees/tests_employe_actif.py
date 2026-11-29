"""Employe actif : date_debauchage vide ou pas encore passee (lookup date_debauchage__actif)."""
from datetime import date, timedelta
from unittest import mock

from django.test import TestCase

from apps.employees.models import Employe
from apps.organization.models import Base, Organisation

AUJOURDHUI = date(2026, 11, 29)


@mock.patch('apps.employees.lookups.aujourdhui', return_value=AUJOURDHUI)
class EmployeActifTests(TestCase):
    def setUp(self):
        org = Organisation.objects.create(nom_organisation='Org actif')
        base = Base.objects.create(nom_base='Base actif', organisation=org)

        def emp(nom, debauche):
            return Employe.objects.create(nom_employe=nom, nom=nom, base=base, salarie=True,
                                          date_debauchage=debauche)

        self.sans_date = emp('SANS', None)
        self.futur = emp('FUTUR', AUJOURDHUI + timedelta(days=20))
        self.jour_meme = emp('JOUR', AUJOURDHUI)
        self.parti = emp('PARTI', AUJOURDHUI - timedelta(days=1))

    def _noms(self, **filtre):
        return set(Employe.objects.filter(**filtre).values_list('nom', flat=True))

    def test_lookup_actif(self, _today):
        self.assertEqual(self._noms(date_debauchage__actif=True), {'SANS', 'FUTUR', 'JOUR'})

    def test_lookup_inactif(self, _today):
        self.assertEqual(self._noms(date_debauchage__actif=False), {'PARTI'})

    def test_lookup_combinable_avec_q(self, _today):
        from django.db.models import Q
        qs = Employe.objects.filter(Q(date_debauchage__actif=False) | Q(nom='SANS'))
        self.assertEqual(set(qs.values_list('nom', flat=True)), {'PARTI', 'SANS'})

    def test_proprietes(self, _today):
        self.assertTrue(self.sans_date.est_actif)
        self.assertFalse(self.sans_date.debauche_prevue)
        self.assertTrue(self.futur.est_actif)
        self.assertTrue(self.futur.debauche_prevue)
        self.assertTrue(self.jour_meme.est_actif)
        self.assertFalse(self.parti.est_actif)
        self.assertFalse(self.parti.debauche_prevue)
