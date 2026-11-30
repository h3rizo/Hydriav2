import json
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounting.models import BaseDiameX
from apps.billing import views_mobile_forfaitaire as mobile
from apps.billing.models import MobileVolumeOperation, PaiementForfaitaire, PointEau
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage


class MobileForfaitaireTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('chef', password='x')
        self.client = Client()
        self.client.force_login(self.user)
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Ouvrage test', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        self.point = PointEau.objects.create(nomabonne='Abonné A', ouvrage=self.ouvrage, tarifforfaitaire=5000)
        patches = [
            mock.patch.object(mobile, '_get_allowed_ouvrage_ids', return_value=[self.ouvrage.pk]),
            mock.patch('apps.billing.views_encaissement_forfaitaire.get_user_accessible_gestionnaire_ids', return_value=None),
            mock.patch.object(mobile, '_get_or_create_forfaitaire_planning', return_value=(None, True)),
            mock.patch.object(mobile, '_mark_forfaitaire_planning_validated', return_value=False),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, payload):
        return self.client.post('/facturation/api/mobile/forfait/sync/', data=json.dumps(payload),
                                content_type='application/json', HTTP_HOST='www.hydria.mg')

    def invoice_payload(self, quantity=2, day=None):
        return {'local_uuid': str(uuid.uuid4()), 'action': 'invoice', 'items': [{
            'point_id': str(self.point.pk), 'quantite': quantity,
            'date_facture': str(day or timezone.localdate())}]}

    def make_invoice(self):
        response = self.post(self.invoice_payload())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['paiements'][0]

    def test_facturation_calcule_le_montant_au_tarif_du_point(self):
        paiement = self.make_invoice()
        self.assertEqual(paiement['montant'], '10000.00')  # 2 × 5 000 Ar, pas un montant fourni par le téléphone
        self.assertFalse(paiement['encaisse'])
        self.assertFalse(paiement['pointe'])

    def test_rejouer_la_meme_operation_ne_cree_qu_une_facture(self):
        payload = self.invoice_payload()
        self.assertEqual(self.post(payload).status_code, 200)
        self.assertEqual(self.post(payload).status_code, 200)
        self.assertEqual(PaiementForfaitaire.objects.count(), 1)
        self.assertEqual(MobileVolumeOperation.objects.count(), 1)

    def test_facture_en_double_a_la_meme_date_refusee(self):
        self.make_invoice()
        reponse = self.post(self.invoice_payload())
        self.assertEqual(reponse.status_code, 409)
        self.assertEqual(PaiementForfaitaire.objects.count(), 1)

    def test_tarif_absent_refuse(self):
        PointEau.objects.filter(pk=self.point.pk).update(tarifforfaitaire=None)
        self.assertEqual(self.post(self.invoice_payload()).status_code, 409)

    def test_pointage_exige_le_meme_montant_que_l_ecriture(self):
        paiement = self.make_invoice()
        entry = BaseDiameX.objects.create(compte_code='748411', id_access=77, prog='BASE1', montant_in=10000,
                                          description='Paiement forfaitaire', date_rec=timezone.localdate())
        base = {'local_uuid': str(uuid.uuid4()), 'action': 'point', 'diamex_id': entry.pk,
                'items': [{'id': paiement['id'], 'version': paiement['version']}]}
        with mock.patch.object(mobile, 'diamex_segments', return_value={str(self.ouvrage.pk): Decimal('9000')}):
            refus = self.post(base)
        self.assertEqual(refus.status_code, 409)
        base['local_uuid'] = str(uuid.uuid4())
        with mock.patch.object(mobile, 'diamex_segments', return_value={str(self.ouvrage.pk): Decimal('10000')}):
            ok = self.post(base)
        self.assertEqual(ok.status_code, 200, ok.content)
        enregistre = PaiementForfaitaire.objects.get(pk=paiement['id'])
        self.assertEqual((enregistre.numeroDiameX, enregistre.baseDiameX), ('77', 'BASE1'))
        self.assertTrue(enregistre.paye)

    def test_encaissement_pose_la_date_et_cree_une_ligne_diamex_groupee(self):
        base = Base.objects.create(nom_base='Base test', organisation=Organisation.objects.create(nom_organisation='Org'))
        Employe.objects.create(user=self.user, nom='Caissière', nom_employe='Caissière', base=base)
        paiement = self.make_invoice()
        payload = {'local_uuid': str(uuid.uuid4()), 'action': 'collect', 'date': str(timezone.localdate()),
                   'journal_code': '00PERS', 'groupe': True,
                   'items': [{'id': paiement['id'], 'version': paiement['version']}]}
        with mock.patch.object(mobile, 'available_journals', return_value=[{'code': '00PERS', 'nom': 'x'}]):
            reponse = self.post(payload)
            self.assertEqual(reponse.status_code, 200, reponse.content)
            self.assertEqual(len(reponse.json()['diamex_temporaire_ids']), 1)
            enregistre = PaiementForfaitaire.objects.get(pk=paiement['id'])
            self.assertEqual(enregistre.date_encaissement, timezone.localdate())
            self.assertFalse(enregistre.est_paye)  # seul le pointage DiameX confirme le paiement
            payload['local_uuid'] = str(uuid.uuid4())
            self.assertEqual(self.post(payload).status_code, 409)  # déjà encaissée : pas de double ligne DiameX

    def test_pointage_refuse_si_la_facture_a_change(self):
        paiement = self.make_invoice()
        PaiementForfaitaire.objects.filter(pk=paiement['id']).update(quantite=3, montant=Decimal('15000'))
        entry = BaseDiameX.objects.create(compte_code='748411', id_access=78, prog='BASE1', montant_in=10000,
                                          description='x', date_rec=timezone.localdate())
        reponse = self.post({'local_uuid': str(uuid.uuid4()), 'action': 'point', 'diamex_id': entry.pk,
                             'items': [{'id': paiement['id'], 'version': paiement['version']}]})
        self.assertEqual(reponse.status_code, 409)

    def test_bootstrap_liste_puis_pack(self):
        paiement = self.make_invoice()
        with mock.patch.object(mobile, '_allowed_ouvrages', return_value=Ouvrage.objects.filter(pk=self.ouvrage.pk)):
            liste = self.client.get('/facturation/api/mobile/forfait/bootstrap/', HTTP_HOST='www.hydria.mg').json()
            pack = self.client.get(f'/facturation/api/mobile/forfait/bootstrap/?ouvrage_id={self.ouvrage.pk}',
                                   HTTP_HOST='www.hydria.mg').json()
        self.assertEqual(liste['ouvrages'][0]['nom'], 'Ouvrage test')
        self.assertEqual([p['id'] for p in pack['paiements']], [paiement['id']])
        self.assertEqual(pack['points'][0]['nom'], 'Abonné A')
        self.assertTrue(pack['peut_facturer'])

    def test_authentification_obligatoire(self):
        reponse = Client().post('/facturation/api/mobile/forfait/sync/', data='{}',
                                content_type='application/json', HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (401, 403, 302))
