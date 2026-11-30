import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings

from apps.filemanager import views
from apps.knowledge.models import KnowledgeAttachment, KnowledgeItem

PJ_PATH = 'knowledge/pj/ab/abcdef/contrat.pdf'


class ProvenanceEtAffectationsTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        for relative in (PJ_PATH, 'photos/releve.jpg'):
            path = Path(self.media) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'x')
        self.user = get_user_model().objects.create_user('directeur', password='x')
        self.mails = [
            KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Contrat Mahambo', sender_email='a@b.mg',
                                         direction='recu'),
            KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Re: Contrat Mahambo', sender_email='moi@b.mg',
                                         direction='envoye'),
        ]
        # Même fichier joint à deux mails (stockage partagé par empreinte).
        for mail in self.mails:
            KnowledgeAttachment.objects.create(item=mail, filename='contrat.pdf', sha256='abcdef', file=PJ_PATH)
        self.factory = RequestFactory()

    def _list(self, directeur, **params):
        request = self.factory.get('/fichiers/', params)
        request.user = self.user
        captured = {}

        def fake_render(_request, _template, context):
            captured.update(context)
            return HttpResponse('ok')

        with override_settings(MEDIA_ROOT=self.media), \
                mock.patch.object(views, 'is_directeur_poste', return_value=directeur), \
                mock.patch.object(views, 'render', side_effect=fake_render):
            views.file_list(request)
        return captured

    def test_directeur_voit_le_mail_d_origine_et_la_provenance_des_autres(self):
        context = self._list(directeur=True)
        files = {f.relative_path: f for f in context['files']}
        pj = files[PJ_PATH]
        self.assertEqual({m['title'] for m in pj.origin_mails}, {'Contrat Mahambo', 'Re: Contrat Mahambo'})
        self.assertIn('/memoire/piece-jointe/', pj.local_url)
        self.assertEqual(files['photos/releve.jpg'].origin_label, 'Photos terrain')
        self.assertEqual(files['photos/releve.jpg'].origin_mails, [])
        self.assertIsNotNone(context['assign_options'])

    def test_pieces_jointes_de_la_memoire_cachees_aux_autres(self):
        context = self._list(directeur=False)
        paths = [f.relative_path for f in context['files']]
        self.assertNotIn(PJ_PATH, paths)
        self.assertIn('photos/releve.jpg', paths)
        self.assertIsNone(context['assign_options'])

    def test_recherche_par_objet_du_mail(self):
        context = self._list(directeur=True, name='mahambo')
        self.assertEqual([f.relative_path for f in context['files']], [PJ_PATH])

    def test_affecter_le_fichier_affecte_tous_ses_mails(self):
        from apps.geography.models import Region
        region = Region.objects.create(nom_region='Analamanga')
        request = self.factory.post('/fichiers/affecter/', {'path': PJ_PATH, 'region': str(region.pk),
                                                            'next': '/fichiers/?page=2'})
        request.user = self.user
        with mock.patch.object(views, 'is_directeur_poste', return_value=True), \
                mock.patch.object(views.messages, 'success'):
            response = views.file_assign(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/fichiers/?page=2')
        for mail in self.mails:
            mail.refresh_from_db()
            self.assertEqual(mail.region_id, region.pk)

    def test_affecter_refuse_hors_directeur(self):
        from apps.geography.models import Region
        region = Region.objects.create(nom_region='Analamanga')
        request = self.factory.post('/fichiers/affecter/', {'path': PJ_PATH, 'region': str(region.pk)})
        request.user = self.user
        with mock.patch.object(views, 'is_directeur_poste', return_value=False), \
                mock.patch.object(views.messages, 'error'):
            views.file_assign(request)
        for mail in self.mails:
            mail.refresh_from_db()
            self.assertIsNone(mail.region_id)


    def test_affecter_enregistre_workflow_et_mots_cles(self):
        request = self.factory.post('/fichiers/affecter/', {'path': PJ_PATH, 'workflow': 'compta',
                                                            'tags': 'Contrat, Mahambo', 'next': '/fichiers/'})
        request.user = self.user
        with mock.patch.object(views, 'is_directeur_poste', return_value=True),                 mock.patch.object(views.messages, 'success'):
            views.file_assign(request)
        for mail in self.mails:
            mail.refresh_from_db()
            self.assertEqual(mail.workflow, 'compta')
            self.assertEqual(sorted(t.name for t in mail.tags.all()), ['Contrat', 'Mahambo'])
        # Le bouton du fichier ressort ces valeurs pour pré-remplir le modal.
        pj = {f.relative_path: f for f in self._list(directeur=True)['files']}[PJ_PATH]
        self.assertEqual(pj.assign_ids['workflow'], 'compta')
        self.assertEqual(pj.assign_ids['tags'], 'Contrat, Mahambo')

    def test_options_de_cascade_region_district_commune(self):
        from apps.geography.models import Commune, District, Region
        from apps.knowledge.assignment import assignment_options
        region = Region.objects.create(nom_region='Analamanga')
        district = District.objects.create(nom_district='Manjakandriana', region=region)
        commune = Commune.objects.create(nom_commune='Mantasoa', district=district)
        options = assignment_options()
        self.assertIn({'id': str(district.pk), 'name': 'Manjakandriana', 'parent': str(region.pk)}, options['districts'])
        self.assertIn({'id': str(commune.pk), 'name': 'Mantasoa', 'parent': str(district.pk)}, options['communes'])
        self.assertNotIn('', [w['id'] for w in options['workflows']])
