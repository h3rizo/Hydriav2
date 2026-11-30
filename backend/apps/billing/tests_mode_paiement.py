import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from apps.billing import views_suivi_compteurs as vues
from apps.billing.models import ModePaiementReleve, PointEau, Releve
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation


class ModePaiementTerrainTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='x')
        base = Base.objects.create(nom_base='Base', organisation=Organisation.objects.create(nom_organisation='Org'))
        Employe.objects.create(user=self.user, nom='Agent', nom_employe='Agent', base=base)
        self.client = Client()
        self.client.force_login(self.user)
        self.point = PointEau.objects.create(nomabonne='Abonné A')
        self.releve = Releve.objects.create(
            point_eau=self.point, abonne='Abonné A', datereleve=date(2026, 9, 5), ancienindex=0, nouvelindex=10,
            consommation=10, statut='impaye', montant=Decimal('5500'))
        patcher = mock.patch.object(vues, '_points_accessibles', return_value=PointEau.objects.all())
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **extra):
        data = {'releve_id': str(self.releve.pk), 'mode': 'abonne', 'passages_rates': '2',
                'date_paiement': str(timezone.localdate()), 'local_uuid': str(uuid.uuid4())}
        data.update(extra)
        return self.client.post('/facturation/api/mode-paiement-terrain/', data, HTTP_HOST='www.hydria.mg')

    def test_paiement_chez_l_abonne_apres_deux_passages_rates(self):
        reponse = self.post()
        self.assertEqual(reponse.status_code, 200, reponse.content)
        mode = ModePaiementReleve.objects.get(releve=self.releve)
        self.assertEqual((mode.mode, mode.passages_rates), ('abonne', 2))
        self.assertEqual(reponse.json()['libelle'], "Chez l'abonné après 2 passage(s) raté(s)")

    def test_passages_rates_ignores_hors_paiement_chez_l_abonne(self):
        self.post(mode='mvola', passages_rates='3')
        self.assertEqual(ModePaiementReleve.objects.get(releve=self.releve).passages_rates, 0)

    def test_rejouer_la_meme_operation_ne_duplique_pas(self):
        identifiant = str(uuid.uuid4())
        self.post(local_uuid=identifiant)
        self.assertTrue(self.post(local_uuid=identifiant).json().get('duplicate'))
        self.assertEqual(ModePaiementReleve.objects.count(), 1)

    def test_nouvel_envoi_corrige_l_enregistrement(self):
        self.post(mode='bureau')
        self.post(mode='mvola')
        self.assertEqual(ModePaiementReleve.objects.get().mode, 'mvola')

    def test_date_future_et_facture_non_calculee_refusees(self):
        self.assertEqual(self.post(date_paiement=str(timezone.localdate() + timedelta(days=3))).status_code, 400)
        Releve.objects.filter(pk=self.releve.pk).update(montant=None)
        self.assertEqual(self.post().status_code, 400)

    def test_mode_inconnu_refuse(self):
        self.assertEqual(self.post(mode='cheque').status_code, 400)
