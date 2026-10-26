from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.recrutement import gmail_import as g


class ClassementPiecesTests(SimpleTestCase):
    def test_role_par_nom_avec_underscores_et_abreviations(self):
        self.assertEqual(g.role_par_nom('CV_Jean_Fleury.pdf'), 'cv')
        self.assertEqual(g.role_par_nom('LM ONG Saokoja .pdf'), 'lettre')
        self.assertEqual(g.role_par_nom('Lettre de motivation.pdf'), 'lettre')
        self.assertEqual(g.role_par_nom('101CURRICILUM VITAE.pdf'), 'cv')
        self.assertIsNone(g.role_par_nom('valy.pdf'))
        self.assertIsNone(g.role_par_nom('CV ET LM LANDO.pdf'))  # ambigu : ni l'un ni l'autre

    def test_un_seul_fichier_est_le_cv(self):
        cv, lettre, autres = g.classer_pieces([('scan0001.pdf', b'x')])
        self.assertEqual(cv[0], 'scan0001.pdf')
        self.assertIsNone(lettre)

    def test_cv_deduit_quand_lettre_et_un_seul_fichier_neutre(self):
        pieces = [('Lettre_motivation_X.pdf', b'a'), ('valy.pdf', b'b'), ('Diplome licence.pdf', b'c')]
        cv, lettre, autres = g.classer_pieces(pieces)
        self.assertEqual(cv[0], 'valy.pdf')
        self.assertEqual(lettre[0], 'Lettre_motivation_X.pdf')
        self.assertEqual([a[0] for a in autres], ['Diplome licence.pdf'])

    def test_deux_fichiers_sans_indice_ne_sont_pas_devines(self):
        cv, lettre, autres = g.classer_pieces([('a.pdf', b'1'), ('b.pdf', b'2')])
        self.assertIsNone(cv)
        self.assertEqual(len(autres), 2)


class NomsTests(SimpleTestCase):
    def test_nom_en_majuscules(self):
        self.assertEqual(g.separer_nom_prenom('Ranto RANDRIAMIALISOA'), ('Randriamialisoa', 'Ranto', True))

    def test_nom_incertain(self):
        nom, prenom, certain = g.separer_nom_prenom('Prisca Tsara')
        self.assertFalse(certain)
        self.assertEqual((nom, prenom), ('Tsara', 'Prisca'))

    def test_nom_depuis_objet_zaraspace(self):
        objet = 'Candidature — Chargé(e) des relations sociales — Mangelant NETSA'
        self.assertEqual(g.nom_depuis_objet(objet), 'Mangelant NETSA')


class ApiAccesTests(TestCase):
    def test_les_apis_gmail_exigent_un_compte_staff(self):
        url = reverse('recrutement:api_gmail_lister')
        self.assertEqual(self.client.post(url, '{}', content_type='application/json').status_code, 302)
        User.objects.create_user('simple', password='x')
        self.client.login(username='simple', password='x')
        self.assertEqual(self.client.post(url, '{}', content_type='application/json').status_code, 302)
