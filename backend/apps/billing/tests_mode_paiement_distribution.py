"""Mode de paiement d'une facture (app terrain) : date de distribution de la facture.

Lancer : python manage.py test apps.billing.tests_mode_paiement_distribution --testrunner django.test.runner.DiscoverRunner
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from apps.billing.models import ModePaiementReleve, PointEau, Releve
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation

URL = '/facturation/api/mode-paiement-terrain/'


class ModePaiementDistributionTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user('agent_distribution', password='x')
        organisation = Organisation.objects.create(nom_organisation='Org Test')
        base = Base.objects.create(nom_base='Base Test', organisation=organisation)
        Employe.objects.create(user=user, nom_employe='Agent Test', nom='Test', surnom='AG', base=base)
        self.client = Client()
        self.client.force_login(user)
        self.point = PointEau.objects.create(idxls='1')
        self.releve = Releve.objects.create(
            point_eau=self.point, abonne='Test', datereleve=date(2026, 9, 5), ancienindex=0, nouvelindex=10,
            consommation=10, volume_non_facture=0, volume_facture=10, montant=Decimal('5000'),
        )
        patcher = mock.patch('apps.billing.views_suivi_compteurs._points_accessibles', return_value=PointEau.objects.all())
        patcher.start()
        self.addCleanup(patcher.stop)

    def envoyer(self, **extra):
        data = {'releve_id': str(self.releve.id), 'mode': 'mvola', 'date_paiement': timezone.localdate().isoformat(),
                'local_uuid': str(uuid.uuid4()), **extra}
        return self.client.post(URL, data)

    def test_la_distribution_est_enregistree(self):
        hier = (timezone.localdate() - timedelta(days=5)).isoformat()
        rep = self.envoyer(date_distribution=hier)
        self.assertEqual(rep.status_code, 200, rep.content)
        entree = ModePaiementReleve.objects.get(releve=self.releve)
        self.assertEqual(entree.date_distribution.isoformat(), hier)

    def test_sans_distribution_rien_ne_change(self):
        rep = self.envoyer()
        self.assertEqual(rep.status_code, 200, rep.content)
        self.assertIsNone(ModePaiementReleve.objects.get(releve=self.releve).date_distribution)

    def test_distribution_dans_le_futur_refusee(self):
        demain = (timezone.localdate() + timedelta(days=1)).isoformat()
        rep = self.envoyer(date_distribution=demain, date_paiement=demain)
        self.assertEqual(rep.status_code, 400)
        self.assertFalse(ModePaiementReleve.objects.filter(releve=self.releve).exists())

    def test_distribution_apres_le_paiement_refusee(self):
        jour = timezone.localdate()
        rep = self.envoyer(date_distribution=jour.isoformat(), date_paiement=(jour - timedelta(days=2)).isoformat())
        self.assertEqual(rep.status_code, 400)
        self.assertIn('après le paiement', rep.json()['error'])

    def test_une_correction_remplace_la_distribution(self):
        jour = timezone.localdate()
        self.envoyer(date_distribution=(jour - timedelta(days=9)).isoformat())
        self.envoyer(date_distribution=(jour - timedelta(days=4)).isoformat())
        entree = ModePaiementReleve.objects.get(releve=self.releve)
        self.assertEqual(entree.date_distribution, jour - timedelta(days=4))
