from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from apps.employees.models import Poste
from apps.organization.models import Organisation
from apps.recrutement.models import EntretienQuestion, QuestionTest


def _xlsx(lignes):
    wb = Workbook()
    ws = wb.active
    for ligne in lignes:
        ws.append(ligne)
    out = BytesIO()
    wb.save(out)
    return SimpleUploadedFile('q.xlsx', out.getvalue(), content_type='application/vnd.ms-excel')


ENTETE_TEST = ['Poste', 'Ordre', 'Type', 'Question', 'Options (QCM)', 'Reponse attendue', 'Points', 'Active']


class ImportQuestionsExcelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(
            username='admin_import_q', email='a@example.com', password='x')
        org = Organisation.objects.create(
            nom_organisation='Org import', type_organisation=Organisation.TYPE_GESTIONNAIRE)
        cls.poste = Poste.objects.create(nom_poste='Assistant admin', organisation=org)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('recrutement:importer_questions_excel')

    def test_import_tous_types_et_idempotence(self):
        lignes = [
            ENTETE_TEST,
            ['assistant ADMIN', 1, 'QCM', 'Capitale ?', 'A. Tana\nB. Toamasina', 'b', 2, 'Oui'],
            ['Assistant admin', None, 'Oui/Non', 'Recu ?', None, 'Oui', None, None],
            ['Assistant admin', 3, 'Chiffres', 'Jours ?', None, 7, 1, 'Non'],
            ['Assistant admin', 4, 'Texte libre', 'Qualites ?', None, 'rigueur,ecoute', 3, 'Oui'],
        ]
        r = self.client.post(self.url, {'excel_file': _xlsx(lignes)}).json()
        self.assertTrue(r['success'], r)
        self.assertEqual((r['created'], r['updated'], r['errors_total']), (4, 0, 0))
        qcm = QuestionTest.objects.get(texte_question='Capitale ?')
        self.assertEqual(qcm.options_qcm, 'Tana|Toamasina')
        self.assertEqual(qcm.reponse_correcte, 'B')
        self.assertEqual(QuestionTest.objects.get(texte_question='Recu ?').reponse_correcte, 'oui')
        self.assertEqual(QuestionTest.objects.get(texte_question='Recu ?').ordre, 2)
        self.assertFalse(QuestionTest.objects.get(texte_question='Jours ?').active)

        r2 = self.client.post(self.url, {'excel_file': _xlsx(lignes)}).json()
        self.assertEqual((r2['created'], r2['updated']), (0, 4))
        self.assertEqual(QuestionTest.objects.count(), 4)

    def test_erreurs_ligne_par_ligne(self):
        lignes = [
            ENTETE_TEST,
            ['Inconnu', 1, 'QCM', 'Q1', 'a|b', 'A', 1, 'Oui'],
            ['Assistant admin', 1, 'Bizarre', 'Q2', None, 'x', 1, 'Oui'],
            ['Assistant admin', 1, 'QCM', 'Q3', 'seule', 'A', 1, 'Oui'],
            ['Assistant admin', 1, 'QCM', 'Q4', 'a|b', 'D', 1, 'Oui'],
            ['Assistant admin', 1, 'Oui/Non', 'Q5', None, 'peut-etre', 1, 'Oui'],
            ['Assistant admin', 1, 'Texte libre', 'Q6', None, 'ok', 1, 'Oui'],
        ]
        r = self.client.post(self.url, {'excel_file': _xlsx(lignes)}).json()
        self.assertEqual(r['created'], 1)
        self.assertEqual(r['errors_total'], 5)
        self.assertEqual(QuestionTest.objects.count(), 1)

    def test_simulation_n_ecrit_rien(self):
        lignes = [ENTETE_TEST, ['Assistant admin', 1, 'Texte libre', 'Q', None, 'ok', 1, 'Oui']]
        r = self.client.post(self.url, {'excel_file': _xlsx(lignes), 'simulation': '1'}).json()
        self.assertTrue(r['simulation'])
        self.assertEqual(r['created'], 1)
        self.assertEqual(QuestionTest.objects.count(), 0)

    def test_colonnes_manquantes_et_fichier_absent(self):
        r = self.client.post(self.url, {'excel_file': _xlsx([['Poste', 'Question'], ['x', 'y']])})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()['success'])
        self.assertEqual(self.client.post(self.url).status_code, 400)

    def test_acces_refuse_aux_non_staff(self):
        self.client.logout()
        user = get_user_model().objects.create_user(username='simple', password='x')
        self.client.force_login(user)
        r = self.client.post(self.url, {'excel_file': _xlsx([ENTETE_TEST])})
        self.assertNotEqual(r.status_code, 200)

    def test_export_puis_reimport(self):
        QuestionTest.objects.create(
            poste=self.poste, type_question='qcm', texte_question='Q',
            options_qcm='X|Y|Z', reponse_correcte='C', points=2, ordre=1)
        export = self.client.get(reverse('recrutement:exporter_questions_excel'))
        fichier = SimpleUploadedFile('e.xlsx', export.content)
        r = self.client.post(self.url, {'excel_file': fichier}).json()
        self.assertEqual((r['created'], r['updated'], r['errors_total']), (0, 1, 0), r)

    def test_modele_telechargeable_et_importable(self):
        resp = self.client.get(reverse('recrutement:modele_questions_excel'))
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(BytesIO(resp.content))
        self.assertEqual(wb.sheetnames, ['Questions', 'Instructions', 'Postes'])
        r = self.client.post(self.url, {'excel_file': SimpleUploadedFile('m.xlsx', resp.content)}).json()
        self.assertEqual((r['created'], r['errors_total']), (4, 0), r)


class ImportQuestionsEntretienExcelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(
            username='admin_import_e', email='b@example.com', password='x')
        org = Organisation.objects.create(
            nom_organisation='Org import 2', type_organisation=Organisation.TYPE_GESTIONNAIRE)
        cls.poste = Poste.objects.create(nom_poste='Directeur adjoint', organisation=org)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('recrutement:importer_questions_entretien_excel')

    def test_import_et_mise_a_jour(self):
        lignes = [
            ['Poste', 'Ordre', 'Question', 'Active'],
            ['Directeur adjoint', 1, 'Parlez de vous', 'Oui'],
            ['Directeur adjoint', None, 'Vos limites ?', 'Non'],
            ['Nulle part', 1, 'X', 'Oui'],
        ]
        r = self.client.post(self.url, {'excel_file': _xlsx(lignes)}).json()
        self.assertEqual((r['created'], r['errors_total']), (2, 1))
        self.assertFalse(EntretienQuestion.objects.get(texte_question='Vos limites ?').active)
        r2 = self.client.post(self.url, {'excel_file': _xlsx(lignes)}).json()
        self.assertEqual((r2['created'], r2['updated']), (0, 2))

    def test_export_puis_reimport_et_modele(self):
        EntretienQuestion.objects.create(poste=self.poste, texte_question='Q', ordre=1)
        export = self.client.get(reverse('recrutement:exporter_questions_entretien_excel'))
        r = self.client.post(self.url, {'excel_file': SimpleUploadedFile('e.xlsx', export.content)}).json()
        self.assertEqual((r['created'], r['updated'], r['errors_total']), (0, 1, 0))
        modele = self.client.get(reverse('recrutement:modele_questions_entretien_excel'))
        self.assertEqual(modele.status_code, 200)
