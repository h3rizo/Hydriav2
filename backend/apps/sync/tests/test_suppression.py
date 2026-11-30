"""Suppression d'un fichier du dossier technique : l'ancienne liste et la synchronisation restent cohérentes."""
import shutil
import tempfile

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse

from apps.organization.models import OuvrageDossierTechnique
from apps.sync.models import Fichier, SyncChange
from apps.sync.tests.test_api import BaseSync


class SuppressionJumeauTests(BaseSync):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp(prefix='hydria-media-')
        self.addCleanup(shutil.rmtree, self.media, True)
        reglage = override_settings(MEDIA_ROOT=self.media)
        reglage.enable()
        self.addCleanup(reglage.disable)

    def deposer(self, nom, contenu, user=None):
        reponse = self.client_pour(user or self.user_a).post('/api/sync/upload', {
            'fichier': SimpleUploadedFile(nom, contenu), 'categorie': 'dossier_technique',
            'entity_type': 'ouvrage', 'entity_id': str(self.ouvrage_a.id),
        }, format='multipart')
        self.assertEqual(reponse.status_code, 201, reponse.content)
        return Fichier.objects.get(pk=reponse.json()['id'])

    def ancien(self, nom, contenu):
        dossier = OuvrageDossierTechnique(ouvrage=self.ouvrage_a, nom_affichage=nom)
        dossier.fichier.save(nom, ContentFile(contenu), save=True)
        return dossier

    def supprimer_ancien(self, dossier, user=None):
        client = Client()
        client.force_login(user or self.user_a)
        return client.post(reverse('organization:ouvrage_dossier_technique_delete', args=[dossier.pk]))

    def test_le_jumeau_synchronise_est_supprime_avec_l_ancien_fichier(self):
        contenu = b'%PDF-1.4 dossier technique'
        jumeau = self.deposer('Fiche.pdf', contenu)
        ancien = self.ancien('Fiche.pdf', contenu)

        reponse = self.supprimer_ancien(ancien)

        self.assertEqual(reponse.status_code, 302)
        self.assertFalse(OuvrageDossierTechnique.objects.filter(pk=ancien.pk).exists())
        jumeau.refresh_from_db()
        self.assertIsNotNone(jumeau.deleted_at, "le fichier synchronisé ne doit pas réapparaître dans le modal ni sur les PC")
        self.assertTrue(SyncChange.objects.filter(fichier=jumeau, action='delete').exists(), "les PC sont prévenus")

    def test_un_fichier_synchronise_different_n_est_pas_touche(self):
        autre_contenu = self.deposer('Fiche.pdf', b'%PDF-1.4 version PC modifiee')
        meme_nom_autre_contenu = self.ancien('Fiche.pdf', b'%PDF-1.4 ancienne version')
        autre_nom = self.deposer('Autre.pdf', b'%PDF-1.4 ancienne version')

        self.supprimer_ancien(meme_nom_autre_contenu)

        autre_contenu.refresh_from_db()
        autre_nom.refresh_from_db()
        self.assertIsNone(autre_contenu.deleted_at, "même nom mais contenu différent : ce n'est pas le jumeau")
        self.assertIsNone(autre_nom.deleted_at, "même contenu mais nom différent : ce n'est pas le jumeau")

    def test_l_ancienne_suppression_reussit_meme_sans_jumeau(self):
        ancien = self.ancien('Seul.pdf', b'%PDF-1.4 seul')
        reponse = self.supprimer_ancien(ancien)
        self.assertEqual(reponse.status_code, 302)
        self.assertFalse(OuvrageDossierTechnique.objects.filter(pk=ancien.pk).exists())

    def test_un_utilisateur_sans_droit_ne_supprime_rien(self):
        contenu = b'%PDF-1.4 protege'
        jumeau = self.deposer('Fiche.pdf', contenu)
        ancien = self.ancien('Fiche.pdf', contenu)

        self.supprimer_ancien(ancien, user=self.user_b)  # autre organisation : accès refusé au dossier technique

        self.assertTrue(OuvrageDossierTechnique.objects.filter(pk=ancien.pk).exists())
        jumeau.refresh_from_db()
        self.assertIsNone(jumeau.deleted_at)

    def test_l_api_supprime_toujours_un_fichier_synchronise(self):
        jumeau = self.deposer('Fiche.pdf', b'%PDF-1.4 api')
        reponse = self.client_pour(self.user_a).delete(f'/api/fichiers/{jumeau.id}/')
        self.assertEqual(reponse.status_code, 200, reponse.content)
        jumeau.refresh_from_db()
        self.assertIsNotNone(jumeau.deleted_at)
        self.assertEqual(jumeau.version, 2)
        liste = self.client_pour(self.user_a).get(
            f'/api/fichiers/?entity_type=ouvrage&entity_id={self.ouvrage_a.id}&categorie=dossier_technique').json()
        self.assertEqual(liste['fichiers'], [], "plus listé dans le modal")
        autre = self.client_pour(self.user_b).delete(f'/api/fichiers/{jumeau.id}/')
        self.assertEqual(autre.status_code, 404, "une autre organisation ne voit même pas le fichier")
