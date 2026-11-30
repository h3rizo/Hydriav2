import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.employees.models import Poste
from apps.organization.models import Organisation
from .models import AvisCandidat, CandidatPreconfigure
from .views_gestion import calculer_recommandation_partagee


class AvisCandidatTests(TestCase):
    def setUp(self):
        self.poste = Poste.objects.create(
            nom_poste='Agent test',
            organisation=Organisation.objects.create(nom_organisation='Org test'),
        )
        self.candidat = CandidatPreconfigure.objects.create(email='c@x.mg', poste=self.poste)
        self.u1 = User.objects.create_user('u1', password='x', is_staff=True)
        self.u2 = User.objects.create_user('u2', password='x', is_staff=True)

    def _save(self, user, reco, commentaire=''):
        self.client.force_login(user)
        return self.client.post(
            reverse('recrutement:api_avis_candidat_save', args=[self.candidat.id]),
            data=json.dumps({'recommandation': reco, 'commentaire': commentaire}),
            content_type='application/json',
        )

    def test_un_avis_par_utilisateur_modifiable(self):
        self._save(self.u1, 'test', 'bon CV')
        self._save(self.u1, 'cote', 'finalement non')
        self.assertEqual(AvisCandidat.objects.filter(candidat=self.candidat).count(), 1)
        self.assertEqual(AvisCandidat.objects.get(auteur=self.u1).recommandation, 'cote')

    def test_plusieurs_evaluateurs_et_resume(self):
        self._save(self.u1, 'test')
        data = self._save(self.u2, 'test').json()
        self.assertEqual(data['resume']['total'], 2)
        self.assertEqual(data['resume']['votes']['test'], 2)
        self.assertEqual(data['resume']['partagee'], 'test')
        self.assertEqual([a['est_moi'] for a in data['avis']], [False, True])

    def test_recommandation_invalide_refusee(self):
        self.assertEqual(self._save(self.u1, 'banane').status_code, 400)

    def test_acces_refuse_hors_staff(self):
        simple = User.objects.create_user('simple', password='x')
        self.assertNotEqual(self._save(simple, 'test').status_code, 200)

    def test_retirer_son_avis(self):
        self._save(self.u1, 'test')
        self.client.post(reverse('recrutement:api_avis_candidat_supprimer', args=[self.candidat.id]))
        self.assertEqual(AvisCandidat.objects.count(), 0)

    def test_regle_partagee(self):
        v = lambda t, c, e: {'test': t, 'cote': c, 'eliminer': e}
        self.assertIsNone(calculer_recommandation_partagee(v(0, 0, 0)))
        self.assertIsNone(calculer_recommandation_partagee(v(1, 0, 0)))  # un seul avis
        self.assertEqual(calculer_recommandation_partagee(v(2, 0, 0)), 'test')
        self.assertEqual(calculer_recommandation_partagee(v(2, 1, 0)), 'test')
        self.assertEqual(calculer_recommandation_partagee(v(1, 0, 2)), 'eliminer')
        self.assertEqual(calculer_recommandation_partagee(v(2, 0, 1)), 'test')
        self.assertEqual(calculer_recommandation_partagee(v(1, 0, 1)), 'cote')  # desaccord
        self.assertEqual(calculer_recommandation_partagee(v(1, 1, 1)), 'cote')
        self.assertEqual(calculer_recommandation_partagee(v(2, 0, 2)), 'cote')  # egalite


class PostesRecrutementTests(TestCase):
    def setUp(self):
        org = Organisation.objects.create(nom_organisation='Org test')
        self.p_ouvert = Poste.objects.create(nom_poste='Chargé des relations sociales', organisation=org)
        self.p_ferme = Poste.objects.create(nom_poste='Ancien poste', organisation=org)
        CandidatPreconfigure.objects.create(email='a@x.mg', poste=self.p_ouvert)
        CandidatPreconfigure.objects.create(email='b@x.mg', poste=self.p_ferme)
        self.user = User.objects.create_user('staff', password='x', is_staff=True)
        self.client.force_login(self.user)

    def _cloturer(self, *postes):
        return self.client.post(
            reverse('recrutement:api_postes_recrutement_save'),
            data=json.dumps({'postes': [{'id': str(p.id), 'cloture': True} for p in postes]}),
            content_type='application/json',
        )

    def _emails(self, **params):
        data = self.client.get(reverse('recrutement:api_liste_candidats'), params).json()
        return sorted(c['email'] for c in data['candidats'])

    def test_poste_cloture_masque_par_defaut(self):
        self.assertEqual(self._emails(), ['a@x.mg', 'b@x.mg'])  # ouverts par defaut
        self._cloturer(self.p_ferme)
        self.assertEqual(self._emails(), ['a@x.mg'])
        self.assertEqual(self._emails(cloture='1'), ['a@x.mg', 'b@x.mg'])

    def test_reouvrir_un_poste(self):
        self._cloturer(self.p_ferme)
        self.client.post(
            reverse('recrutement:api_postes_recrutement_save'),
            data=json.dumps({'postes': [{'id': str(self.p_ferme.id), 'cloture': False}]}),
            content_type='application/json',
        )
        self.assertEqual(self._emails(), ['a@x.mg', 'b@x.mg'])

    def test_liste_des_postes_avec_etat(self):
        self._cloturer(self.p_ferme)
        postes = {p['nom']: p for p in self.client.get(reverse('recrutement:api_postes_recrutement')).json()['postes']}
        self.assertFalse(postes['Chargé des relations sociales']['cloture'])
        self.assertTrue(postes['Ancien poste']['cloture'])
        self.assertEqual(postes['Ancien poste']['nb_candidats'], 1)

    def test_page_candidats_s_affiche(self):
        self._cloturer(self.p_ferme)
        r = self.client.get(reverse('recrutement:gestion_candidats'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'data-cloture="1"')


class ReouvertureTests(TestCase):
    """Nouveaux candidats et repostulants apres la reouverture d'un poste."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import PosteRecrutement
        org = Organisation.objects.create(nom_organisation='Org test')
        self.poste = Poste.objects.create(nom_poste='Chargé des relations sociales', organisation=org)
        self.user = User.objects.create_user('staff', password='x', is_staff=True)
        self.client.force_login(self.user)
        maintenant = timezone.now()
        self.ancien = CandidatPreconfigure.objects.create(email='ancien@x.mg', poste=self.poste)
        self.repostule = CandidatPreconfigure.objects.create(email='repost@x.mg', poste=self.poste)
        self.nouveau = CandidatPreconfigure.objects.create(email='nouveau@x.mg', poste=self.poste)
        CandidatPreconfigure.objects.filter(pk__in=[self.ancien.pk, self.repostule.pk]).update(
            date_creation=maintenant - timedelta(days=60))
        self.ouverture = maintenant - timedelta(days=5)
        PosteRecrutement.objects.create(poste=self.poste, cloture=False, date_ouverture=self.ouverture)
        CandidatPreconfigure.objects.filter(pk=self.repostule.pk).update(
            date_derniere_candidature=maintenant - timedelta(days=1))

    def _liste(self, **params):
        data = self.client.get(reverse('recrutement:api_liste_candidats'), params).json()
        return {c['email']: c['nouveaute'] for c in data['candidats']}

    def test_badges_nouveau_et_repostule(self):
        self.assertEqual(self._liste(), {'ancien@x.mg': '', 'repost@x.mg': 'repostule', 'nouveau@x.mg': 'nouveau'})

    def test_filtre_nouveaux_seulement(self):
        self.assertEqual(sorted(self._liste(nouveaux='1')), ['nouveau@x.mg', 'repost@x.mg'])

    def test_sans_reouverture_aucun_badge(self):
        from .models import PosteRecrutement
        PosteRecrutement.objects.filter(poste=self.poste).update(date_ouverture=None)
        self.assertEqual(set(self._liste().values()), {''})

    def test_reouvrir_un_poste_enregistre_la_date(self):
        from .models import PosteRecrutement
        def save(cloture):
            return self.client.post(
                reverse('recrutement:api_postes_recrutement_save'),
                data=json.dumps({'postes': [{'id': str(self.poste.id), 'cloture': cloture}]}),
                content_type='application/json')
        save(True)
        PosteRecrutement.objects.filter(poste=self.poste).update(date_ouverture=None)
        save(False)
        self.assertIsNotNone(PosteRecrutement.objects.get(poste=self.poste).date_ouverture)


class ImportRepostulantTests(TestCase):
    """Un nouveau mail d'un candidat deja connu met son dossier a jour au lieu d'etre ignore."""

    def setUp(self):
        import tempfile
        from django.test import override_settings
        self._media = tempfile.TemporaryDirectory()
        self._ov = override_settings(MEDIA_ROOT=self._media.name)
        self._ov.enable()
        org = Organisation.objects.create(nom_organisation='Org test')
        self.poste = Poste.objects.create(nom_poste='Chargé des relations sociales', organisation=org)
        self.autre_poste = Poste.objects.create(nom_poste='Autre poste', organisation=org)
        self.dossier = CandidatPreconfigure.objects.create(
            email='repost@x.mg', poste=self.poste, screening_statut='invite_test',
            commentaire_analyse='Note initiale')

    def tearDown(self):
        self._ov.disable()
        self._media.cleanup()

    def _importer(self, poste, date_rfc):
        import email.message
        from unittest import mock
        from . import gmail_import as g
        msg = email.message.EmailMessage()
        msg['From'] = 'Repost <repost@x.mg>'
        msg['Subject'] = 'Nouvelle candidature'
        msg['Date'] = date_rfc
        msg.set_content('Je repostule')
        msg.add_attachment(b'%PDF-1', maintype='application', subtype='pdf', filename='CV_Repost.pdf')

        class FauxImap:
            def uid(self, *args):
                return 'OK', [(b'1 (BODY[] {1}', msg.as_bytes())]

        with mock.patch.object(g, 'connexion') as cx:
            cx.return_value.__enter__.return_value = FauxImap()
            return g.importer_mail('1', poste, extraire=False)

    def test_mail_plus_recent_met_le_dossier_a_jour_en_conservant_le_statut(self):
        r = self._importer(self.poste, 'Mon, 01 Jan 2035 10:00:00 +0300')
        self.assertEqual(r['statut'], 'repostule')
        self.dossier.refresh_from_db()
        self.assertEqual(self.dossier.screening_statut, 'invite_test')  # tout est conserve
        self.assertEqual(self.dossier.date_derniere_candidature.year, 2035)
        self.assertIn('A repostulé', self.dossier.commentaire_analyse)
        self.assertIn('Note initiale', self.dossier.commentaire_analyse)
        self.assertTrue(self.dossier.cv.name)
        self.assertEqual(CandidatPreconfigure.objects.filter(email='repost@x.mg').count(), 1)

    def test_mail_plus_ancien_reste_deja_importe(self):
        r = self._importer(self.poste, 'Mon, 01 Jan 2001 10:00:00 +0300')
        self.assertEqual(r['statut'], 'deja')

    def test_autre_poste_reste_deja_importe(self):
        r = self._importer(self.autre_poste, 'Mon, 01 Jan 2035 10:00:00 +0300')
        self.assertEqual(r['statut'], 'deja')
        self.assertIn('Chargé des relations sociales', r['message'])
