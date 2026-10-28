"""Tests d'integration des seuils par compteur : service, serialisation, API de validation.

Lancer : python manage.py test apps.organization.tests_seuils_compteurs_vue --testrunner django.test.runner.DiscoverRunner
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing import seuils_compteurs as sc
from apps.billing import services_seuils_compteurs as svc
from apps.billing.models import CompteurTete, HistoriqueSeuilCompteurTete, ReleveCompteurTete
from apps.organization import views_compteurs_releves as vues


def _creer_releves(compteur, ecarts, tete=100, debut=date(2025, 9, 1)):
    index = Decimal('0')
    ReleveCompteurTete.objects.create(
        compteur_tete=compteur, date_releve=debut, ancien_index=0, nouvel_index=0,
        volume_tete=0, volume_aval=0, ecart_volume=0,
    )
    for i, ecart in enumerate(ecarts, start=1):
        aval = Decimal(str(tete * (1 - ecart / 100.0))).quantize(Decimal('0.01'))
        ReleveCompteurTete.objects.create(
            compteur_tete=compteur, date_releve=debut + timedelta(days=30 * i),
            ancien_index=index, nouvel_index=index + tete, volume_tete=tete,
            volume_aval=aval, ecart_volume=Decimal(tete) - aval, nb_points_eau_aval=3,
        )
        index += tete


class ServiceSeuilsTests(TestCase):
    def setUp(self):
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-SEUIL')
        _creer_releves(self.compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])

    def test_periodes_ignorent_le_releve_initial(self):
        self.assertEqual(len(svc.periodes_du_compteur(self.compteur)), 7)

    def test_recalcul_ne_valide_rien_puis_validation_archive(self):
        seuil, proposition = svc.recalculer_proposition(self.compteur)
        self.assertEqual(proposition.categorie, sc.STABLE)
        self.assertEqual(seuil.mode, 'propose')
        self.assertAlmostEqual(float(seuil.proposition_ecart_reference), -7.6, places=1)

        user = get_user_model().objects.create_user('resp', password='x')
        svc.valider_seuil(seuil, user, commentaire='ok')
        seuil.refresh_from_db()
        self.assertEqual(seuil.mode, 'valide')
        self.assertEqual(seuil.categorie, sc.STABLE)
        self.assertEqual(HistoriqueSeuilCompteurTete.objects.filter(seuil=seuil).count(), 1)

    def test_serialisation_classement_non_evaluable_puis_norme(self):
        releve = ReleveCompteurTete.objects.filter(compteur_tete=self.compteur).latest('date_releve')
        releve = ReleveCompteurTete.objects.select_related('compteur_tete__ouvrage').get(pk=releve.pk)
        # L'aval reel est calcule a la volee ; on fournit ici la valeur stockee.
        aval = (releve.volume_aval, [])
        self.assertEqual(vues._serialize_releve(releve, downstream_data=aval)['classement'], sc.NON_EVALUABLE)

        seuil, _ = svc.recalculer_proposition(self.compteur)
        svc.valider_seuil(seuil, None)
        releve = ReleveCompteurTete.objects.select_related('compteur_tete__ouvrage').get(pk=releve.pk)
        ligne = vues._serialize_releve(releve, downstream_data=(releve.volume_aval, []))
        self.assertEqual(ligne['classement'], sc.NORME)
        self.assertFalse(ligne['explication_required'])


class ApiSeuilsTests(TestCase):
    def setUp(self):
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-API')
        _creer_releves(self.compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])
        self.staff = get_user_model().objects.create_user('staff', password='x', is_staff=True)
        self.simple = get_user_model().objects.create_user('simple', password='x')

    def test_validation_reservee_aux_responsables(self):
        client = Client()
        client.force_login(self.simple)
        url = f'/organisations/compteurs/releves/api/seuils/{self.compteur.id}/recalculer/'
        self.assertIn(client.post(url, HTTP_HOST='www.hydria.mg').status_code, (403, 404))

    def test_page_et_export_se_chargent_avec_les_nouvelles_colonnes(self):
        client = Client()
        client.force_login(self.staff)
        reponse = client.get('/organisations/compteurs/releves/', HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (200, 302))
        export = client.get('/organisations/compteurs/releves/export-excel/', HTTP_HOST='www.hydria.mg')
        self.assertIn(export.status_code, (200, 302))

    def test_cause_autre_exige_un_texte(self):
        releve = ReleveCompteurTete.objects.filter(compteur_tete=self.compteur).latest('date_releve')
        client = Client()
        client.force_login(self.staff)
        url = f'/organisations/compteurs/releves/api/{releve.id}/cause/'
        reponse = client.post(url, {'cause_ecart': 'autre'}, HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (400, 404))


class ConclusionsM3JourTests(TestCase):
    def setUp(self):
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-M3J')
        _creer_releves(self.compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])
        self.staff = get_user_model().objects.create_user('staff2', password='x', is_staff=True)

    def _ligne_derniere(self):
        releve = ReleveCompteurTete.objects.select_related('compteur_tete__ouvrage').filter(
            compteur_tete=self.compteur).latest('date_releve')
        return vues._serialize_releve(releve, downstream_data=(releve.volume_aval, [object()] * 4))

    def test_champs_m3_par_jour_et_conclusion_non_evaluable_sans_seuil_valide(self):
        ligne = self._ligne_derniere()
        self.assertAlmostEqual(ligne['m3_jour'], 100 / 30, places=2)
        self.assertAlmostEqual(ligne['m3_point_jour'], 100 / 30 / 4, places=3)
        self.assertEqual(ligne['niveau'], sc.NON_EVALUABLE)

    def test_conclusion_reseau_bon_apres_validation(self):
        seuil, _ = svc.recalculer_proposition(self.compteur)
        svc.valider_seuil(seuil, None)
        ligne = self._ligne_derniere()
        self.assertEqual(ligne['niveau'], sc.BON)
        self.assertEqual(ligne['niveau_badge'], 'badge-info')


class RenduPageM3JourTests(TestCase):
    def test_la_page_s_affiche_avec_les_tuiles_m3_par_jour(self):
        from django.test import RequestFactory
        from unittest import mock

        compteur = CompteurTete.objects.create(numerocompteur='CT-RENDU')
        _creer_releves(compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])
        seuil, _ = svc.recalculer_proposition(compteur)
        svc.valider_seuil(seuil, None)
        user = get_user_model().objects.create_user('rendu', password='x', is_staff=True)
        requete = RequestFactory().get('/organisations/compteurs/releves/')
        requete.user = user
        requete.session = {}
        with mock.patch.object(vues, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()), \
                mock.patch.object(vues, '_selected_ouvrage_from_request', return_value=([], None)), \
                mock.patch.object(vues, '_get_downstream_measured_elements', return_value=([], [])), \
                mock.patch('django.contrib.messages.get_messages', return_value=[]):
            reponse = vues.compteurs_releves_list(requete)
        self.assertEqual(reponse.status_code, 200)
        html = reponse.content.decode('utf-8')
        for attendu in ('Écart L / jour', "Écart L / point d'eau / jour", 'Conclusion', 'Écart L/pt/j',
                        'Catégories de compteurs', 'Données insuffisantes', 'À remplacer ou réparer', 'Jamais relevés'):
            self.assertIn(attendu, html)
        self.assertNotIn('% des compteurs', html)   # plus de pourcentages dans les bandeaux


class ParametresEtActionsGroupeesTests(TestCase):
    def setUp(self):
        from django.core.cache import cache  # noqa: F401  (cache des parametres propre au module)
        svc._cache_parametres['valeur'] = None
        self.staff = get_user_model().objects.create_user('resp3', password='x', is_staff=True)
        self.compteurs = []
        for i, ecarts in enumerate(([-9, -8, -7.6, -7, -6, -7.6], [-60, 40, 90, -30, 70, 5, -80]), start=1):
            c = CompteurTete.objects.create(numerocompteur=f'CT-GRP-{i}')
            _creer_releves(c, ecarts)
            self.compteurs.append(c)

    def test_parametres_par_defaut_puis_modification_et_validation_de_coherence(self):
        self.assertEqual(svc.parametres_m3_jour().acceptable_max_m3_jour, 1.0)
        svc.enregistrer_parametres({'acceptable_max_m3_jour': 2, 'investiguer_max_m3_jour': 5}, self.staff)
        self.assertEqual(svc.parametres_m3_jour().investiguer_max_m3_jour, 5.0)
        with self.assertRaises(ValueError):
            svc.enregistrer_parametres({'acceptable_max_m3_jour': 9})   # > a investiguer
        with self.assertRaises(ValueError):
            svc.enregistrer_parametres({'plancher_m3_jour': -1})

    def test_api_parametres_reservee_aux_responsables(self):
        from django.test import RequestFactory
        simple = get_user_model().objects.create_user('simple3', password='x')
        post = RequestFactory().post('/x/', {'acceptable_max_m3_jour': '1.5'})
        post.user = simple
        self.assertEqual(vues.api_compteurs_parametres_conclusions(post).status_code, 403)
        post.user = self.staff
        self.assertEqual(vues.api_compteurs_parametres_conclusions(post).status_code, 200)
        self.assertEqual(svc.parametres_m3_jour().acceptable_max_m3_jour, 1.5)

    def test_validation_groupee_ne_valide_que_les_categories_choisies(self):
        svc.recalculer_tout(self.compteurs)
        nombre = svc.valider_propositions(self.compteurs, self.staff, [sc.STABLE, sc.ECART_STRUCTUREL])
        self.assertEqual(nombre, 1)   # le stable ; l'instable reste a valider
        modes = {c.numerocompteur: c.seuil.mode for c in CompteurTete.objects.select_related('seuil').filter(pk__in=[c.pk for c in self.compteurs])}
        self.assertEqual(modes, {'CT-GRP-1': 'valide', 'CT-GRP-2': 'propose'})
        # idempotent
        self.assertEqual(svc.valider_propositions(self.compteurs, self.staff, [sc.STABLE]), 0)

    def test_categorie_automatique_et_compteur_casse(self):
        c = self.compteurs[0]
        c.statut = 'en_panne'
        c.save()
        code, source = vues._categorie_compteur(CompteurTete.objects.prefetch_related('releves_compteur_tete').get(pk=c.pk),
                                                svc.parametres_m3_jour())
        self.assertEqual((code, source), (sc.A_REMPLACER, 'auto'))


class AffichageEnLitresTests(TestCase):
    def test_champs_en_litres_par_jour(self):
        compteur = CompteurTete.objects.create(numerocompteur='CT-LITRES')
        _creer_releves(compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])
        releve = ReleveCompteurTete.objects.select_related('compteur_tete__ouvrage').filter(
            compteur_tete=compteur).latest('date_releve')
        ligne = vues._serialize_releve(releve, downstream_data=(releve.volume_aval, [object()] * 4))
        self.assertAlmostEqual(ligne['ecart_l_jour'], ligne['ecart_m3_jour'] * 1000, places=6)
        self.assertAlmostEqual(ligne['ecart_l_point_jour'], ligne['ecart_m3_point_jour'] * 1000, places=6)
        self.assertEqual(vues._en_litres(None), None)
        self.assertAlmostEqual(vues._en_litres(0.056), 56.0)
