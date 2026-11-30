import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.employees.models import Poste
from apps.organization.models import Organisation
from apps.recrutement.models import (
    Candidat, PosteRecrutement, QuestionTest, ReponseCandidat, SessionTest,
)
from apps.recrutement.views import _creer_session_test


class _Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username='adm_dn', email='a@x.com', password='x')
        org = Organisation.objects.create(
            nom_organisation='Org dn', type_organisation=Organisation.TYPE_GESTIONNAIRE)
        cls.poste = Poste.objects.create(nom_poste='Poste dn', organisation=org)
        cls.q_qcm = QuestionTest.objects.create(
            poste=cls.poste, type_question='qcm', texte_question='Q1', options_qcm='a|b',
            reponse_correcte='a', points=2, ordre=1)
        cls.q_libre = QuestionTest.objects.create(
            poste=cls.poste, type_question='texte_libre', texte_question='Q2',
            reponse_correcte='rigueur', points=3, ordre=2)
        cls.candidat = Candidat.objects.create(
            nom='Doe', prenom='Jane', email='jane@x.com', telephone='1', experience='e',
            formation='f', poste_souhaite=cls.poste,
            cv=SimpleUploadedFile('cv.pdf', b'%PDF'), lettre_motivation=SimpleUploadedFile('l.pdf', b'%PDF'))

    def setUp(self):
        self.client.force_login(self.admin)

    def post(self, name, kwargs=None, data=None):
        return self.client.post(
            reverse(f'recrutement:{name}', kwargs=kwargs), json.dumps(data or {}),
            content_type='application/json')


class DureeTestTests(_Base):
    def test_defaut_30_minutes_sans_reglage(self):
        self.assertEqual(_creer_session_test(self.candidat).duree_limite, 30)

    def test_duree_du_poste_appliquee_a_la_session(self):
        r = self.post('api_durees_test_save', data={'postes': [{'id': str(self.poste.id), 'duree_test': 45}]})
        self.assertEqual(r.status_code, 200, r.content)
        poste = [p for p in r.json()['postes'] if p['id'] == str(self.poste.id)][0]
        self.assertEqual(poste['duree_test'], 45)
        self.assertEqual(_creer_session_test(self.candidat).duree_limite, 45)

    def test_duree_invalide_refusee(self):
        for valeur in (0, -5, 'abc', 2.5, True, 10000, None):
            r = self.post('api_durees_test_save',
                          data={'postes': [{'id': str(self.poste.id), 'duree_test': valeur}]})
            self.assertEqual(r.status_code, 400, valeur)
        self.assertFalse(PosteRecrutement.objects.filter(poste=self.poste).exists())

    def test_pages_de_gestion_affichent_les_nouveaux_controles(self):
        questions = self.client.get(reverse('recrutement:gestion_questions'))
        self.assertContains(questions, 'openDureesModal')
        resultats = self.client.get(reverse('recrutement:gestion_resultats'))
        self.assertContains(resultats, 'saveSessionDuree')
        self.assertContains(resultats, 'Note retenue')

    def test_liste_des_durees(self):
        r = self.client.get(reverse('recrutement:api_durees_test')).json()
        self.assertEqual([p['duree_test'] for p in r['postes'] if p['id'] == str(self.poste.id)], [30])

    def test_prolonger_une_session_expiree_la_rouvre(self):
        session = _creer_session_test(self.candidat)
        SessionTest.objects.filter(id=session.id).update(
            date_debut=timezone.now() - timedelta(minutes=40), statut='expire')
        r = self.post('api_session_duree', {'session_id': session.id}, {'duree_limite': 60})
        self.assertEqual(r.status_code, 200, r.content)
        session.refresh_from_db()
        self.assertEqual((session.duree_limite, session.statut), (60, 'en_cours'))

    def test_duree_trop_courte_reste_expiree(self):
        session = _creer_session_test(self.candidat)
        SessionTest.objects.filter(id=session.id).update(
            date_debut=timezone.now() - timedelta(minutes=40), statut='expire')
        self.post('api_session_duree', {'session_id': session.id}, {'duree_limite': 35})
        session.refresh_from_db()
        self.assertEqual(session.statut, 'expire')

    def test_session_soumise_non_modifiable(self):
        session = SessionTest.objects.create(candidat=self.candidat, statut='termine')
        r = self.post('api_session_duree', {'session_id': session.id}, {'duree_limite': 60})
        self.assertEqual(r.status_code, 400)


class CorrectionNotesTests(_Base):
    def setUp(self):
        super().setUp()
        self.session = SessionTest.objects.create(
            candidat=self.candidat, statut='en_cours', date_debut=timezone.now(), score_total=5)
        self.r1 = ReponseCandidat.objects.create(session=self.session, question=self.q_qcm, reponse_donnee='b')
        self.r2 = ReponseCandidat.objects.create(
            session=self.session, question=self.q_libre, reponse_donnee='tres rigoureux')
        for r in (self.r1, self.r2):
            r.evaluer()
        self.session.statut = 'termine'
        self.session.save()
        self.session.calculer_score()

    def corriger(self, reponse, **data):
        return self.post('api_corriger_reponse', {'reponse_id': reponse.id}, data)

    def test_note_auto_de_depart(self):
        self.assertEqual((self.r1.points_obtenus, self.r2.points_obtenus), (0, 0))
        self.assertEqual(self.session.score_obtenu, 0)

    def test_correction_recalcule_le_score_et_garde_la_note_auto(self):
        r = self.corriger(self.r2, points=3, commentaire='Rigoureux, accepte')
        self.assertEqual(r.status_code, 200, r.content)
        corps = r.json()
        self.assertEqual(corps['session']['score_obtenu'], 3)
        self.assertEqual(corps['session']['pourcentage'], 60.0)
        self.r2.refresh_from_db()
        self.assertTrue(self.r2.corrige_manuellement)
        self.assertTrue(self.r2.est_correcte)
        self.assertEqual(self.r2.points_auto, 0)
        self.assertEqual(self.r2.commentaire_correction, 'Rigoureux, accepte')

    def test_points_partiels(self):
        self.corriger(self.r2, points=1)
        self.r2.refresh_from_db()
        self.assertEqual(self.r2.points_obtenus, 1)
        self.assertFalse(self.r2.est_correcte)

    def test_points_hors_bornes_refuses(self):
        for valeur in (-1, 4, 'x', 1.5, None, True):
            self.assertEqual(self.corriger(self.r2, points=valeur).status_code, 400, valeur)
        self.r2.refresh_from_db()
        self.assertFalse(self.r2.corrige_manuellement)

    def test_reevaluation_n_ecrase_pas_une_correction(self):
        self.corriger(self.r2, points=3)
        self.r2.refresh_from_db()
        self.r2.evaluer()
        self.r2.refresh_from_db()
        self.assertEqual(self.r2.points_obtenus, 3)

    def test_restaurer_la_note_auto(self):
        self.corriger(self.r2, points=3, commentaire='x')
        r = self.corriger(self.r2, restaurer=True)
        self.assertEqual(r.json()['session']['score_obtenu'], 0)
        self.r2.refresh_from_db()
        self.assertFalse(self.r2.corrige_manuellement)
        self.assertEqual((self.r2.points_obtenus, self.r2.commentaire_correction), (0, ''))

    def test_test_non_termine_non_corrigeable(self):
        SessionTest.objects.filter(id=self.session.id).update(statut='en_cours')
        self.assertEqual(self.corriger(self.r1, points=1).status_code, 400)

    def test_detail_session_expose_les_champs_de_correction(self):
        self.corriger(self.r1, points=2)
        d = self.client.get(reverse('recrutement:api_resultats_session', kwargs={'session_id': self.session.id})).json()
        rep = [x for x in d['reponses'] if x['id'] == str(self.r1.id)][0]
        self.assertTrue(rep['corrige_manuellement'])
        self.assertEqual(rep['points_auto'], 0)
        self.assertTrue(d['session']['modifiable'])
        self.assertEqual(d['session']['duree_limite'], 30)

    def test_acces_refuse_aux_non_staff(self):
        self.client.logout()
        self.client.force_login(get_user_model().objects.create_user(username='simple_dn', password='x'))
        self.assertNotEqual(self.corriger(self.r1, points=1).status_code, 200)
