from io import StringIO
from types import SimpleNamespace

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from .classification import References, apply_classification, classify, norm
from .models import KnowledgeItem

REGION_ANALANJIROFO = 10
REFS = References(
    regions=[(REGION_ANALANJIROFO, 'Analanjirofo'), (11, 'Analamanga')],
    communes=[(1, 'Mahambo', REGION_ANALANJIROFO), (2, 'Ampasina', REGION_ANALANJIROFO)],
    ouvrages=[(100, 'AEP Mahambo Centre', [1]), (101, 'Mahambo', [1])],
    linked_commune_ids=[1, 2],
    employes=[(7, 'CHRISTIAN'), (8, 'HERIZO'), (9, 'Rakoto')],
)


def mail(title, sender='Quelconque', content='', attachments=None):
    return SimpleNamespace(title=title, sender_name=sender, sender_email='', content=content,
                           attachments=attachments, pk=None)


class ClassifyTests(SimpleTestCase):
    def check(self, item, tags, workflow):
        result = classify(item, REFS)
        self.assertEqual((result['tags'], result['workflow']), (tags, workflow), result)
        return result

    def test_norm(self):
        self.assertEqual(norm('  Sélection   QUORA é '), 'selection quora e')

    def test_recrutement(self):
        self.check(mail("Candidature pour le poste d'Agent de recouvrement"), 'RH / Recrutement', 'rh')

    def test_carburant(self):
        self.check(mail('Suivi carburant décembre'), 'Logistique / Carburant', 'compta')

    def test_banque(self):
        self.check(mail('SGMADA RELEVE DE COMPTE - 01/01/2023', 'MADAGASIKARA Societe generale'),
                   'Finance / Banque', 'compta')

    def test_tarification(self):
        self.check(mail('Re: Tarification sociale / étude score'), 'Exploitation / Tarification', 'exploitation')

    def test_compteurs_de_tete(self):
        self.check(mail('Re: Capitalisation des compteurs de tetes'), 'Exploitation / Compteurs de tête', 'compteur_tete')

    def test_commune_region_employe(self):
        result = self.check(mail('Compte rendu de la rencontre avec la Commune de Mahambo 09/11/2026', 'Jean Christian TSIRA'),
                            'Partenaires / Secteur EAH & État', 'partenariat')  # égalité objet, corps vide : 1er du tableau
        self.assertEqual((result['commune'], result['region'], result['correspondent']), (1, REGION_ANALANJIROFO, 7))
        self.assertIsNone(result['ouvrage'])  # « Mahambo » est aussi une commune : jamais candidat ouvrage

    def test_ouvrage_donne_sa_commune(self):
        result = classify(mail('Panne AEP Mahambo Centre'), REFS)
        self.assertEqual((result['ouvrage'], result['commune'], result['region']), (100, 1, REGION_ANALANJIROFO))

    def test_region_par_mot_cle(self):
        result = classify(mail('Planning Analamanga'), REFS)
        self.assertEqual(result['region'], 11)

    def test_sharepoint(self):
        result = self.check(mail('jeanchristiantsira19 suppression d’un élément dans Plannings', 'SharePoint Online'),
                            'Notifications SharePoint Plannings', 'planning')
        self.assertEqual((result['region'], result['commune'], result['correspondent']), (None, None, None))

    def test_hors_perimetre_expediteur(self):
        result = self.check(mail('Disponible mercredi 11 novembre : Le Gospel de Noël', 'Netflix'), 'Hors périmètre', '')
        self.assertEqual(result['method'], 'expediteur')

    def test_sans_objet_a_qualifier(self):
        result = self.check(mail('Mail sans objet', 'Herizo Razafintsalama'), 'À qualifier', '')
        self.assertIsNone(result['correspondent'])  # herizo exclu

    def test_egalite_departagee_par_le_corps(self):
        body = 'hydria ' * 6 + 'vps'
        self.check(mail('Re: Argumentaire pour un 2nd VPS pour hydria', 'Natasha AYMON', body), 'Hydria', '')
        self.check(mail('Re: Argumentaire pour un 2nd VPS pour hydria', 'Natasha AYMON', 'vps ' * 6), 'IT / Hébergement & comptes', '')

    def test_objet_personnel_et_newsletter_corps(self):
        self.check(mail('Réunion école des enfants'), 'Hors périmètre', '')
        result = self.check(mail('Actualités', content='Cliquez ici pour vous desinscrire'), 'Hors périmètre', '')
        self.assertEqual(result['method'], 'newsletter')

    def test_corps_seuil_et_double(self):
        result = self.check(mail('Note', content='budget ' * 5), 'Finance / Budget', 'compta')
        self.assertEqual(result['method'], 'corps')
        self.check(mail('Note', content='budget ' * 4), 'À qualifier', '')
        self.check(mail('Note', content='budget ' * 5 + 'caisse ' * 3), 'À qualifier', '')

    def test_pieces_jointes_comptent_dans_le_corps(self):
        self.check(mail('Note', attachments=['budget ' * 6]), 'Finance / Budget', 'compta')


class ApplyTests(TestCase):
    def make(self, **kwargs):
        defaults = dict(kind=KnowledgeItem.EMAIL, title='Suivi carburant', sender_name='Quelconque')
        defaults.update(kwargs)
        return KnowledgeItem.objects.create(**defaults)

    def test_applique_sur_mail_vierge(self):
        item = self.make()
        self.assertIsNotNone(apply_classification(item, refs=REFS))
        item.refresh_from_db()
        self.assertEqual(item.workflow, 'compta')
        self.assertEqual([t.name for t in item.tags.all()], ['Logistique / Carburant'])

    def test_ne_touche_pas_une_affectation_existante(self):
        item = self.make(workflow='rh')
        self.assertIsNone(apply_classification(item, refs=REFS))
        item.refresh_from_db()
        self.assertEqual(item.workflow, 'rh')
        self.assertFalse(item.tags.exists())

    def test_commande_dry_run_n_ecrit_rien(self):
        item = self.make()
        out = StringIO()
        call_command('classer_memoire', '--dry-run', '--limit', '10', stdout=out)
        item.refresh_from_db()
        self.assertEqual(item.workflow, '')
        self.assertFalse(item.tags.exists())
        self.assertIn('Logistique / Carburant', out.getvalue())
        call_command('classer_memoire', stdout=StringIO())
        item.refresh_from_db()
        self.assertEqual(item.workflow, 'compta')


class TreeTests(SimpleTestCase):
    def test_tag_tree_groupe_par_categorie(self):
        from .tree import build_tag_tree
        rows = [('RH / Paie & primes', 3), ('RH / Recrutement', 5), ('Hydria', 2), ('Mon mot-cle', 1), ('Finance / Budget', 0)]
        tree = build_tag_tree(rows, active_tag='RH / Paie & primes')
        self.assertEqual([g['label'] for g in tree], ['RH', 'Hydria', 'Mon mot-cle'])  # ordre du tableau, inconnus à la fin
        rh = tree[0]
        self.assertEqual((rh['count'], rh['open'], rh['solo']), (8, True, False))
        self.assertEqual([leaf['label'] for leaf in rh['leaves']], ['Recrutement', 'Paie & primes'])
        self.assertTrue(tree[1]['solo'])
        self.assertNotIn('Finance', [g['label'] for g in tree])  # thèmes vides masqués

    def test_geo_tree_region_commune_ouvrage(self):
        from .tree import build_geo_tree
        rows = [(1, 'Analanjirofo', 5, 'Mahambo', 100, 'AEP Mahambo', 2),
                (1, 'Analanjirofo', 5, 'Mahambo', None, None, 3),
                (1, 'Analanjirofo', None, None, None, None, 1),
                (None, None, 6, 'Isolee', None, None, 1)]
        tree = build_geo_tree(rows, active_ouvrage='100')
        self.assertEqual([r['name'] for r in tree], ['Analanjirofo', 'Sans région'])
        region = tree[0]
        self.assertEqual(region['count'], 6)
        self.assertTrue(region['open'])
        self.assertEqual([c['name'] for c in region['communes']], ['Mahambo', 'Sans commune'])
        mahambo = region['communes'][0]
        self.assertEqual((mahambo['count'], mahambo['open'], mahambo['ouvrages'][0]['count']), (5, True, 2))


class WorkspaceTreeViewTests(TestCase):
    def test_page_affiche_les_arbres_et_filtre(self):
        from unittest import mock
        from django.contrib.auth import get_user_model
        from .models import KnowledgeTag
        user = get_user_model().objects.create_user('dir', password='x')
        self.client.force_login(user)
        item = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Budget 2027')
        item.tags.add(KnowledgeTag.objects.create(name='Finance / Budget'))
        KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Autre')
        with mock.patch('apps.knowledge.views.is_directeur_poste', return_value=True):
            page = self.client.get('/memoire/')
            self.assertContains(page, 'Finance')
            self.assertContains(page, 'memory-tree')
            filtered = self.client.get('/memoire/', {'tag': 'Finance / Budget'})
            self.assertEqual([i.title for i in filtered.context['items']], ['Budget 2027'])
            bad = self.client.get('/memoire/', {'region': 'pas-un-id'})
            self.assertEqual(bad.status_code, 200)


class ImportanceTests(TestCase):
    def setUp(self):
        from unittest import mock
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_user('dir2', password='x'))
        patcher = mock.patch('apps.knowledge.views.is_directeur_poste', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.item = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Urgent')
        self.other = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='Banal')

    def post(self, value):
        return self.client.post(f'/memoire/{self.item.id}/importance/', {'importance': value})

    def test_changer_puis_effacer(self):
        response = self.post('5')
        self.assertEqual(response.json(), {'importance': 5, 'label': 'Très important'})
        self.item.refresh_from_db()
        self.assertEqual(self.item.importance, 5)
        self.assertEqual(self.post('').json()['importance'], None)
        self.item.refresh_from_db()
        self.assertIsNone(self.item.importance)

    def test_valeur_invalide_refusee_en_json(self):
        for bad in ('0', '6', 'abc'):
            response = self.post(bad)
            self.assertEqual(response.status_code, 400)
            self.assertIn('error', response.json())

    def test_filtre_et_etoiles_sur_les_cartes(self):
        self.post('4')
        page = self.client.get('/memoire/')
        self.assertContains(page, 'data-imp')
        self.assertContains(page, 'Important')
        self.assertEqual([i.title for i in self.client.get('/memoire/', {'importance': ['4']}).context['items']], ['Urgent'])
        self.assertEqual([i.title for i in self.client.get('/memoire/', {'importance': ['none']}).context['items']], ['Banal'])
        self.assertTrue(self.client.get('/memoire/', {'importance': 'x'}).context['importance_default'])
        self.assertEqual(self.client.get(f'/memoire/{self.item.id}/').status_code, 200)


class SenderImportanceTests(TestCase):
    def setUp(self):
        from unittest import mock
        from django.contrib.auth import get_user_model
        from .models import ExpediteurImportant
        self.ExpediteurImportant = ExpediteurImportant
        self.client.force_login(get_user_model().objects.create_user('dir3', password='x'))
        patcher = mock.patch('apps.knowledge.views.is_directeur_poste', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def mail(self, title, email, importance=None):
        return KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title=title, sender_email=email,
                                            sender_name='X', importance=importance)

    def test_match_employe_par_mail_puis_par_nom(self):
        from apps.employees.models import Employe
        from apps.organization.models import Base, Organisation
        from .importance import match_employe
        base = Base.objects.create(nom_base='B', organisation=Organisation.objects.create(nom_organisation='O'))
        by_mail = Employe.objects.create(nom='TSIRA', surnom='CHRISTIAN', mail='jc@gmail.com', base=base)
        by_name = Employe.objects.create(nom='AYMON', surnom='NATASHA', base=base)
        self.assertEqual(match_employe('JC@gmail.com', 'peu importe'), by_mail)
        self.assertEqual(match_employe('natasha.aymon@interaide.org', 'Natasha AYMON'), by_name)
        self.assertIsNone(match_employe('margot.clarys@interaide.org', 'Margot CLARYS'))

    def test_nouveau_mail_marque_et_jamais_ecrase(self):
        from .importance import apply_sender_importance
        self.ExpediteurImportant.objects.create(email='Natasha.Aymon@interaide.org', importance=5)
        fresh = self.mail('A', 'natasha.aymon@interaide.org')
        manual = self.mail('B', 'natasha.aymon@interaide.org', importance=1)
        stranger = self.mail('C', 'autre@exemple.org')
        for item in (fresh, manual, stranger):
            apply_sender_importance(item)
            item.refresh_from_db()
        self.assertEqual((fresh.importance, manual.importance, stranger.importance), (5, 1, None))

    def test_inactif_ignore_et_application_aux_existants(self):
        from .importance import apply_to_existing
        sender = self.ExpediteurImportant.objects.create(email='a@x.org', importance=4)
        self.ExpediteurImportant.objects.create(email='b@x.org', importance=5, is_active=False)
        a, b = self.mail('A', 'a@x.org'), self.mail('B', 'b@x.org')
        done = self.mail('D', 'a@x.org', importance=2)
        self.assertEqual(apply_to_existing(dry_run=True), {'a@x.org': 1})
        a.refresh_from_db(); self.assertIsNone(a.importance)
        self.assertEqual(apply_to_existing(), {'a@x.org': 1})
        for item in (a, b, done):
            item.refresh_from_db()
        self.assertEqual((a.importance, b.importance, done.importance), (4, None, 2))

    def test_liste_masque_moins_de_3_etoiles_par_defaut(self):
        titles = {n: self.mail(f'mail{n}', 'z@x.org', importance=n) for n in (1, 2, 3, 4, 5)}
        self.mail('mailNone', 'z@x.org')
        shown = lambda params: sorted(i.title for i in self.client.get('/memoire/', params).context['items'])
        self.assertEqual(shown({}), ['mail3', 'mail4', 'mail5', 'mailNone'])
        self.assertEqual(shown({'importance': ['1', '2']}), ['mail1', 'mail2'])
        self.assertEqual(shown({'importance': ['5', '4']}), ['mail4', 'mail5'])
        self.assertEqual(len(shown({'importance': ['5', '4', '3', '2', '1', 'none']})), 6)
        self.assertContains(self.client.get('/memoire/'), '2 masqué')

    def test_filtres_personnes_importantes(self):
        sender = self.ExpediteurImportant.objects.create(email='vip@x.org', label='Vip', importance=5)
        self.ExpediteurImportant.objects.create(email='vip2@x.org', label='Vip2', importance=5)
        self.mail('v1', 'vip@x.org', 5); self.mail('v2', 'VIP2@x.org', 5); self.mail('n1', 'rien@x.org', 5)
        titles = lambda params: sorted(i.title for i in self.client.get('/memoire/', params).context['items'])
        self.assertEqual(titles({'vip': '1'}), ['v1', 'v2'])
        self.assertEqual(titles({'exp': str(sender.id)}), ['v1'])
        self.assertEqual(titles({'exp': 'pas-un-uuid'}), ['n1', 'v1', 'v2'])
        self.assertContains(self.client.get('/memoire/'), 'Personnes importantes')

    def test_page_de_gestion(self):
        page = self.client.get('/memoire/importances/')
        self.assertEqual(page.status_code, 200)
        self.client.post('/memoire/importances/expediteur/', {'email': ' Nouveau@X.org ', 'label': 'Nouveau', 'importance': '4'})
        sender = self.ExpediteurImportant.objects.get(email='nouveau@x.org')
        self.assertEqual((sender.importance, sender.is_active), (4, True))
        self.client.post(f'/memoire/importances/expediteur/{sender.id}/', {'email': sender.email, 'label': 'Nouveau', 'importance': '3'})
        sender.refresh_from_db()
        self.assertEqual((sender.importance, sender.is_active), (3, False))  # case « actif » décochée
        self.assertContains(self.client.get('/memoire/importances/'), 'nouveau@x.org')
        self.client.post(f'/memoire/importances/expediteur/{sender.id}/supprimer/')
        self.assertFalse(self.ExpediteurImportant.objects.exists())
        self.assertEqual(self.client.post('/memoire/importances/expediteur/', {'email': 'pasunmail'}).status_code, 302)
        self.assertFalse(self.ExpediteurImportant.objects.exists())


class TagPickerTests(TestCase):
    def setUp(self):
        from unittest import mock
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_user('dir4', password='x'))
        patcher = mock.patch('apps.knowledge.views.is_directeur_poste', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tags_sans_doublon_malgre_casse_et_accents(self):
        from .models import KnowledgeTag
        from .views import _tags
        existing = KnowledgeTag.objects.create(name='RH / Déclarations sociales')
        got = _tags('rh / declarations SOCIALES, Nouveau, nouveau')
        self.assertEqual([t.name for t in got], ['RH / Déclarations sociales', 'Nouveau'])
        self.assertEqual(KnowledgeTag.objects.count(), 2)
        self.assertEqual(got[0].pk, existing.pk)

    def test_options_et_page_de_detail(self):
        from .assignment import assignment_options
        from .models import KnowledgeTag
        item = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='M')
        item.tags.add(KnowledgeTag.objects.create(name='Finance / Budget'))
        KnowledgeTag.objects.create(name='Hydria')
        groups = assignment_options()['tag_groups']
        self.assertEqual([g['label'] for g in groups], ['Finance', 'Hydria'])
        self.assertEqual(groups[0]['leaves'][0], {'name': 'Finance / Budget', 'label': 'Budget', 'count': 1})
        page = self.client.get(f'/memoire/{item.id}/')
        self.assertContains(page, 'data-tag-picker')
        self.assertContains(page, 'tag_groups')

    def test_affectation_depuis_la_liste(self):
        from .models import KnowledgeTag
        item = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, title='M')
        KnowledgeTag.objects.create(name='Finance / Budget')
        self.client.post(f'/memoire/{item.id}/affecter/', {'tags': 'Finance / Budget, finance / budget'})
        self.assertEqual([t.name for t in item.tags.all()], ['Finance / Budget'])

    def test_import_eml_avec_cases_a_cocher(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import KnowledgeTag
        KnowledgeTag.objects.create(name='Finance / Budget')
        eml = SimpleUploadedFile('m.eml', __import__('apps.knowledge.tests', fromlist=['raw_mail']).raw_mail(message_id='<tag-test@x>', subject='Hello'), content_type='message/rfc822')
        self.client.post('/memoire/mail/importer/', {'eml_file': eml, 'tag': ['Finance / Budget']})
        item = KnowledgeItem.objects.get(source_ref='<tag-test@x>')
        self.assertIn('Finance / Budget', [t.name for t in item.tags.all()])
