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


class RolesForcesTests(SimpleTestCase):
    def test_roles_forces_sans_nom_exploitable(self):
        """Deux fichiers sans indice : le choix manuel de l'utilisateur tranche."""
        from unittest import mock
        import email.message
        msg = email.message.EmailMessage()
        msg['From'] = 'Test <t@example.com>'
        msg['Subject'] = 'Candidature'
        msg.set_content('Bonjour')
        msg.add_attachment(b'%PDF-1', maintype='application', subtype='pdf', filename='a.pdf')
        msg.add_attachment(b'%PDF-2', maintype='application', subtype='pdf', filename='b.pdf')

        class FauxImap:
            def uid(self, *args):
                return 'OK', [(b'1 (BODY[] {1}', msg.as_bytes())]

        class Poste:
            pass

        with mock.patch.object(g, 'connexion') as cx, mock.patch.object(g, '_emails_connus', return_value=set()), \
                mock.patch.object(g, 'CandidatPreconfigure'), mock.patch.object(g, 'transaction'):
            cx.return_value.__enter__.return_value = FauxImap()
            sans = g.importer_mail('1', Poste(), extraire=False)
            self.assertEqual(sans['statut'], 'sans_cv')
            avec = g.importer_mail('1', Poste(), roles={'b.pdf': 'cv', 'a.pdf': 'lettre'}, extraire=False)
            self.assertEqual(avec['statut'], 'ok')
            self.assertEqual(avec['cv'], 'b.pdf')
            self.assertEqual(avec['lettre'], 'fichier')


class MotDePasseMemoriseTests(SimpleTestCase):
    def test_aller_retour_chiffre_et_oubli(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as dossier, \
                mock.patch.object(g.settings, 'BASE_DIR', Path(dossier)):
            self.assertEqual(g.mot_de_passe_memorise(), '')
            g.memoriser_mot_de_passe('abcd efgh ijkl mnop')
            self.assertEqual(g.mot_de_passe_memorise(), 'abcdefghijklmnop')
            self.assertNotIn(b'abcdefgh', (Path(dossier) / 'private' / 'gmail_import.enc').read_bytes())
            self.assertEqual(g.identifiants()[1], 'abcdefghijklmnop')
            self.assertEqual(g.identifiants('xxxx yyyy')[1], 'xxxxyyyy')  # un mot de passe saisi prime
            g.oublier_mot_de_passe()
            self.assertEqual(g.mot_de_passe_memorise(), '')


class RechercheGmailTests(SimpleTestCase):
    def test_operateur_or_reste_en_majuscules_et_exclusions(self):
        from datetime import date
        r = g.construire_recherche(date(2026, 10, 23), None, ['Google', 'ps-eau', 'star link!'], True)
        self.assertIn('after:2026/10/23', r)
        self.assertIn('candidature OR postuler OR demande OR', r)  # pas de passage en minuscules
        self.assertIn('-from:\\"google\\"', r.replace('Google', 'google') if 'Google' in r else r)
        self.assertIn('-from:\\"ps-eau\\"', r)
        self.assertIn('-from:\\"starlink\\"', r)  # caracteres speciaux retires
        self.assertIn('has:attachment', r)

    def test_requete_vide_donne_tous_les_mails(self):
        from datetime import date
        r = g.construire_recherche(date(2026, 10, 23), '', [], False)
        self.assertEqual(r, 'after:2026/10/23 -in:sent')


class ExtractionCvTests(SimpleTestCase):
    def test_nettoyer_profil_valide_dates_et_pretention(self):
        from apps.recrutement import extraction_cv as e
        p = e.nettoyer_profil(e.ProfilCandidat(date_naissance='2001-07-01', domicile='  Alasora  ',
                                               pretention_kar=1500, formation='Bacc+2 ; '))
        self.assertEqual(str(p['date_naissance']), '2001-07-01')
        self.assertEqual(p['domicile'], 'Alasora')
        self.assertEqual(p['formation'], 'Bacc+2')
        self.assertEqual(p['pretention_salariale'], 1500)
        # date impossible, annee seule, pretention saisie en Ariary
        p = e.nettoyer_profil(e.ProfilCandidat(date_naissance='2024-01-01', pretention_kar=1500000))
        self.assertIsNone(p['date_naissance'])
        self.assertEqual(p['pretention_salariale'], 1500)
        self.assertIsNone(e.nettoyer_profil(e.ProfilCandidat(date_naissance='1993'))['date_naissance'])

    def test_sans_cle_api_aucun_appel(self):
        from unittest import mock
        from apps.recrutement import extraction_cv as e
        with mock.patch.object(e, '_cle', return_value=''), mock.patch.object(e, '_appeler_claude') as appel:
            champs, message = e.extraire_profil(('cv.pdf', b'%PDF'), 'lettre', 'Chargé des relations sociales')
        self.assertEqual(champs, {})
        appel.assert_not_called()

    def test_echec_api_ne_bloque_pas(self):
        from unittest import mock
        from apps.recrutement import extraction_cv as e
        texte = 'CV ' + 'expérience ' * 60
        with mock.patch.object(e, '_cle', return_value='k'), \
                mock.patch.object(e, 'texte_document', return_value=texte), \
                mock.patch.object(e, '_appeler_claude', side_effect=RuntimeError('reseau')):
            champs, message = e.extraire_profil(('cv.pdf', b'x'), '', 'Poste')
        self.assertEqual(champs, {})
        self.assertIn('indisponible', message)

    def test_import_remplit_les_champs_extraits(self):
        from unittest import mock
        import email.message
        msg = email.message.EmailMessage()
        msg['From'] = 'Ranto RANDRIA <r@example.com>'
        msg['Subject'] = 'Candidature'
        msg.set_content('Madame, je postule. 034 12 345 67')
        msg.add_attachment(b'%PDF-1', maintype='application', subtype='pdf', filename='CV_Ranto.pdf')

        class FauxImap:
            def uid(self, *args):
                return 'OK', [(b'1 (BODY[] {1}', msg.as_bytes())]

        class Poste:
            nom_poste = 'Chargé des relations sociales'

        champs = {'domicile': 'Alasora', 'formation': 'Bacc+2 en sociologie'}
        with mock.patch.object(g, 'connexion') as cx, mock.patch.object(g, '_emails_connus', return_value=set()), \
                mock.patch.object(g, 'CandidatPreconfigure') as modele, mock.patch.object(g, 'transaction'), \
                mock.patch('apps.recrutement.extraction_cv.extraire_profil', return_value=(champs, 'ok')) as extr:
            cx.return_value.__enter__.return_value = FauxImap()
            r = g.importer_mail('1', Poste())
        self.assertEqual(r['extraction'], 'ok')
        self.assertEqual(r['champs_remplis'], 2)
        self.assertEqual(modele.call_args.kwargs['domicile'], 'Alasora')
        self.assertIn('remplis', modele.call_args.kwargs['commentaire_analyse'])
        extr.assert_called_once()


class MotDePasseRefuseTests(SimpleTestCase):
    def test_nettoyer_secret_retire_espaces_insecables(self):
        self.assertEqual(g.nettoyer_secret('abcd\u00a0efgh ijkl\tmnop\n\u200b'), 'abcdefghijklmnop')

    def test_refus_gmail_donne_un_message_precis_et_oublie_le_memorise(self):
        import imaplib, tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as dossier, mock.patch.object(g.settings, 'BASE_DIR', Path(dossier)):
            g.memoriser_mot_de_passe('abcdefghijklmnop')
            faux = mock.MagicMock()
            faux.login.side_effect = imaplib.IMAP4.error('[AUTHENTICATIONFAILED] Invalid credentials (Failure)')
            with mock.patch.object(g.imaplib, 'IMAP4_SSL', return_value=faux):
                with self.assertRaises(g.GmailErreur) as cm:
                    with g.connexion():       # sans mot de passe saisi : on utilise le memorise
                        pass
            self.assertEqual(cm.exception.code, 'connexion_refusee')
            self.assertIn('refusé', str(cm.exception))
            self.assertEqual(g.mot_de_passe_memorise(), '')   # le memorise mort est oublie

    def test_mot_de_passe_saisi_refuse_ne_supprime_pas_le_memorise(self):
        import imaplib, tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as dossier, mock.patch.object(g.settings, 'BASE_DIR', Path(dossier)):
            g.memoriser_mot_de_passe('abcdefghijklmnop')
            faux = mock.MagicMock()
            faux.login.side_effect = imaplib.IMAP4.error('[AUTHENTICATIONFAILED] Invalid credentials (Failure)')
            with mock.patch.object(g.imaplib, 'IMAP4_SSL', return_value=faux):
                with self.assertRaises(g.GmailErreur):
                    with g.connexion('zzzz zzzz zzzz zzzz'):
                        pass
            self.assertEqual(g.mot_de_passe_memorise(), 'abcdefghijklmnop')

    def test_compte_au_lieu_du_mot_de_passe_application(self):
        self.assertIn("mot de passe d'APPLICATION", g._message_refus('[ALERT] Application-specific password required', 'x@gmail.com'))
