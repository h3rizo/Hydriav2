import shutil
import tempfile
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.employees.forms import ContratForm
from apps.employees.models import Contrat, Employe, Poste
from apps.employees.models_documents import DocumentEmploye
from apps.employees.views_documents import alertes_cdd, alertes_debauche
from apps.organization.models import Base, Organisation

TODAY = date(2026, 11, 8)
MEDIA_TMP = tempfile.mkdtemp(prefix='hydria_docs_rh_')


@override_settings(MEDIA_ROOT=MEDIA_TMP)
@mock.patch('apps.employees.views_documents.aujourdhui_madagascar', return_value=TODAY)
class DocumentsRHTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TMP, ignore_errors=True)

    def setUp(self):
        self.org = Organisation.objects.create(nom_organisation='Hydria Test')
        self.base = Base.objects.create(nom_base='Base Test', organisation=self.org)
        poste_dir = Poste.objects.create(nom_poste='Directeur', organisation=self.org)
        poste_agent = Poste.objects.create(nom_poste='Agent Technique', organisation=self.org)
        poste_caisse = Poste.objects.create(nom_poste='Caissiere', organisation=self.org)

        self.rh_user = User.objects.create_user(username='rh', password='x')
        Employe.objects.create(user=self.rh_user, nom_employe='Dir', nom='DIR', surnom='Dir',
                               base=self.base, poste=poste_dir, salarie=True)
        self.agent_user = User.objects.create_user(username='agent', password='x')
        Employe.objects.create(user=self.agent_user, nom_employe='Agent', nom='AGENT', surnom='Agent',
                               base=self.base, poste=poste_agent, salarie=True)
        self.caisse_user = User.objects.create_user(username='caisse', password='x')
        Employe.objects.create(user=self.caisse_user, nom_employe='Caisse', nom='CAISSE', surnom='Caisse',
                               base=self.base, poste=poste_caisse, salarie=True)

        self.employe = Employe.objects.create(nom_employe='Rabe', nom='RABE', surnom='Rabe',
                                              base=self.base, poste=poste_agent, salarie=True)
        autre_org = Organisation.objects.create(nom_organisation='Autre')
        autre_base = Base.objects.create(nom_base='Autre base', organisation=autre_org)
        self.employe_hors = Employe.objects.create(nom_employe='Hors', nom='HORS', base=autre_base, salarie=True)

    # --- Formulaire contrat -------------------------------------------------
    def _form(self, **extra):
        data = {'employe': self.employe.id, 'debut_contrat': '2026-01-01', **extra}
        return ContratForm(data)

    def test_cdd_exige_une_echeance(self, _today):
        form = self._form(nature_contrat='CDD')
        self.assertFalse(form.is_valid())
        self.assertIn('date_fin_cdd', form.errors)

    def test_cdd_echeance_avant_debut_refusee(self, _today):
        form = self._form(nature_contrat='CDD', date_fin_cdd='2025-12-31')
        self.assertFalse(form.is_valid())

    def test_cdi_efface_echeance(self, _today):
        form = self._form(nature_contrat='CDI', date_fin_cdd='2026-12-31')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save().date_fin_cdd)

    def test_echeance_cdd_ne_rend_pas_le_contrat_inactif(self, _today):
        contrat = Contrat.objects.create(employe=self.employe, debut_contrat=date(2025, 1, 1),
                                         nature_contrat='CDD', date_fin_cdd=date(2025, 6, 30))
        self.assertTrue(contrat.is_active)

    # --- Alertes CDD -------------------------------------------------------
    def test_alertes_cdd_proche_et_depasse(self, _today):
        Contrat.objects.create(employe=self.employe, debut_contrat=date(2026, 1, 1),
                               nature_contrat='CDD', date_fin_cdd=TODAY + timedelta(days=10))
        alertes = alertes_cdd(self.rh_user)
        self.assertEqual(len(alertes), 1)
        self.assertEqual(alertes[0]['jours_restants'], 10)
        self.assertFalse(alertes[0]['depasse'])

        Contrat.objects.all().update(date_fin_cdd=TODAY - timedelta(days=3))
        alertes = alertes_cdd(self.rh_user)
        self.assertTrue(alertes[0]['depasse'])
        self.assertEqual(alertes[0]['jours_depasses'], 3)

    def test_alertes_cdd_ignore_lointain_remplace_clos_et_debauche(self, _today):
        Contrat.objects.create(employe=self.employe, debut_contrat=date(2026, 1, 1),
                               nature_contrat='CDD', date_fin_cdd=TODAY + timedelta(days=90))
        self.assertEqual(alertes_cdd(self.rh_user), [])

        Contrat.objects.all().update(date_fin_cdd=TODAY + timedelta(days=5))
        Contrat.objects.create(employe=self.employe, debut_contrat=date(2026, 10, 1), nature_contrat='CDI')
        self.assertEqual(alertes_cdd(self.rh_user), [], "remplace par un contrat plus recent")

        Contrat.objects.filter(nature_contrat='CDI').delete()
        Contrat.objects.all().update(fin_contrat=TODAY - timedelta(days=1))
        self.assertEqual(alertes_cdd(self.rh_user), [], "contrat clos")

        Contrat.objects.all().update(fin_contrat=None)
        Employe.objects.filter(pk=self.employe.pk).update(date_debauchage=TODAY + timedelta(days=10))
        self.assertEqual(len(alertes_cdd(self.rh_user)), 1, "debauche future : toujours actif")

        Employe.objects.filter(pk=self.employe.pk).update(date_debauchage=TODAY - timedelta(days=1))
        self.assertEqual(alertes_cdd(self.rh_user), [], "employe debauche")

    def test_alertes_debauche_dates_futures_seulement(self, _today):
        self.assertEqual(alertes_debauche(self.rh_user), [])
        Employe.objects.filter(pk=self.employe.pk).update(date_debauchage=TODAY + timedelta(days=12))
        alertes = alertes_debauche(self.rh_user)
        self.assertEqual([a['employe_id'] for a in alertes], [str(self.employe.pk)])
        self.assertEqual(alertes[0]['jours_restants'], 12)

        Employe.objects.filter(pk=self.employe.pk).update(date_debauchage=TODAY)
        self.assertEqual(alertes_debauche(self.rh_user)[0]['jours_restants'], 0, "jour meme : encore actif")

        Employe.objects.filter(pk=self.employe.pk).update(date_debauchage=TODAY - timedelta(days=1))
        self.assertEqual(alertes_debauche(self.rh_user), [], "date passee : inactif, plus d'alerte")

        Employe.objects.filter(pk=self.employe_hors.pk).update(date_debauchage=TODAY + timedelta(days=3))
        self.assertEqual(alertes_debauche(self.rh_user), [], "hors perimetre")

    def test_alertes_cdd_respecte_le_perimetre(self, _today):
        Contrat.objects.create(employe=self.employe_hors, debut_contrat=date(2026, 1, 1),
                               nature_contrat='CDD', date_fin_cdd=TODAY)
        self.assertEqual(alertes_cdd(self.rh_user), [])

    # --- API pieces jointes -------------------------------------------------
    def _upload(self, user, employe, **extra):
        self.client.force_login(user)
        data = {'type_document': 'avertissement',
                'fichier': SimpleUploadedFile('avert.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
                **extra}
        return self.client.post(f'/api/documents-employe/{employe.id}/upload/', data)

    def test_upload_liste_ouverture_suppression(self, _today):
        rep = self._upload(self.rh_user, self.employe, titre='Retard', date_document='2026-11-01')
        self.assertEqual(rep.status_code, 200, rep.content)
        doc_id = rep.json()['document']['id']

        liste = self.client.get(f'/api/documents-employe/{self.employe.id}/').json()
        self.assertEqual([d['id'] for d in liste['documents']], [doc_id])
        self.assertEqual(liste['documents'][0]['date_document'], '2026-11-01')

        fichier = self.client.get(f'/api/documents-employe/document/{doc_id}/fichier/')
        self.assertEqual(fichier.status_code, 200)
        self.assertEqual(b''.join(fichier.streaming_content), b'%PDF-1.4 test')

        rep = self.client.post(f'/api/documents-employe/document/{doc_id}/delete/')
        self.assertTrue(rep.json()['success'])
        self.assertFalse(DocumentEmploye.objects.exists())

    def test_contrat_signe_doit_etre_rattache_a_un_contrat(self, _today):
        rep = self._upload(self.rh_user, self.employe, type_document='contrat')
        self.assertEqual(rep.status_code, 400)
        self.assertFalse(rep.json()['success'])

        contrat = Contrat.objects.create(employe=self.employe, debut_contrat=date(2026, 1, 1))
        rep = self._upload(self.rh_user, self.employe, type_document='avenant', contrat_id=str(contrat.id))
        self.assertEqual(rep.status_code, 200, rep.content)
        self.assertEqual(contrat.documents.count(), 1)

    def test_extension_refusee(self, _today):
        rep = self._upload(self.rh_user, self.employe,
                           fichier=SimpleUploadedFile('virus.exe', b'MZ', content_type='application/octet-stream'))
        self.assertEqual(rep.status_code, 400)

    def test_hors_perimetre_et_sans_droit(self, _today):
        self.assertEqual(self._upload(self.rh_user, self.employe_hors).status_code, 404)
        rep = self._upload(self.agent_user, self.employe)
        self.assertEqual(rep.status_code, 403)
        self.assertFalse(rep.json()['success'])

    def test_caissiere_limitee_aux_mises_a_disposition(self, _today):
        self._upload(self.rh_user, self.employe)  # avertissement
        rep = self._upload(self.caisse_user, self.employe)
        self.assertEqual(rep.status_code, 403)

        rep = self._upload(self.caisse_user, self.employe, type_document='mise_a_disposition')
        self.assertEqual(rep.status_code, 200, rep.content)
        liste = self.client.get(f'/api/documents-employe/{self.employe.id}/').json()
        self.assertEqual({d['type_document'] for d in liste['documents']}, {'mise_a_disposition'})
        self.assertEqual([t['value'] for t in liste['types']], ['mise_a_disposition'])

        avert = DocumentEmploye.objects.get(type_document='avertissement')
        rep = self.client.get(f'/api/documents-employe/document/{avert.id}/fichier/')
        self.assertEqual(rep.status_code, 404)

    def test_pages_affichent_alertes_et_boutons(self, _today):
        Contrat.objects.create(employe=self.employe, debut_contrat=date(2026, 1, 1),
                               nature_contrat='CDD', date_fin_cdd=TODAY + timedelta(days=7))
        self.client.force_login(self.rh_user)
        rep = self.client.get('/employes/list/')
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, 'CDD à régulariser')
        self.assertContains(rep, 'modalDocumentsRH')

        rep = self.client.get('/employes-cascade/')
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, 'CDD à régulariser')
        self.assertContains(rep, 'formNatureContrat')

        rep = self.client.get('/plannings/livraisons/equipements-employes/')
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, "Mises a disposition d'equipements")

        contrats = self.client.get(f'/api/contrats/{self.employe.id}/').json()
        self.assertEqual(contrats[0]['nature_contrat'], 'CDD')
        self.assertEqual(contrats[0]['documents_count'], 0)
