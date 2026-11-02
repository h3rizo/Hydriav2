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
from apps.organization.models import Ouvrage, TypeOuvrage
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
        if reponse.status_code == 200:
            self.assertContains(reponse, 'Afficher Écart L/j')
            self.assertContains(reponse, 'aria-controls="historique-releves"')
            self.assertContains(reponse, 'aria-pressed="false"')
            self.assertContains(reponse, "classList.toggle('hidden', isVisible)")
            self.assertContains(reponse, "historique-releves .colonne-ecart-l-j")
        export = client.get('/organisations/compteurs/releves/export-excel/', HTTP_HOST='www.hydria.mg')
        self.assertIn(export.status_code, (200, 302))

    def test_onglet_categories_par_ouvrage(self):
        from openpyxl import Workbook
        from openpyxl.styles import Font
        from unittest import mock
        wb = Workbook()
        # Le compteur de test n'a pas d'ouvrage : on neutralise le perimetre utilisateur.
        with mock.patch.object(vues, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()):
            vues._ajouter_onglet_categories_par_ouvrage(
                wb, self.staff, None, {}, Font(bold=True), None, None,
            )
        ws = wb['Categories par ouvrage']
        entetes = [c.value for c in ws[1]]
        self.assertEqual(entetes[3], 'Stabilite')
        self.assertEqual(entetes[5], 'Rupture (dernier releve)')
        self.assertEqual(entetes[8], 'Taille de branche')
        lignes = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
        self.assertTrue(any(l[1] == 'CT-API' for l in lignes))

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


class FiltresTuilesClassementTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory
        from unittest import mock

        self.RequestFactory = RequestFactory
        self.mock = mock
        svc._cache_parametres['valeur'] = None
        self.staff = get_user_model().objects.create_user('tuiles', password='x', is_staff=True)
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='Ouvrage de test')
        self.ouvrages = [
            Ouvrage.objects.create(nom_ouvrage=f'Ouvrage {index}', type_ouvrage=type_ouvrage)
            for index in (1, 2)
        ]
        self.compteurs = {}
        self.classements_par_compteur = {
            'rupture_tete': sc.RUPTURE_TETE,
            'rupture_tete_2': sc.RUPTURE_TETE,
            'norme': sc.NORME,
            'rupture_aval': sc.RUPTURE_AVAL,
            'non_evaluable': sc.NON_EVALUABLE,
        }
        for index, key in enumerate(self.classements_par_compteur):
            ouvrage = self.ouvrages[index % len(self.ouvrages)]
            compteur = CompteurTete.objects.create(
                numerocompteur=f'CT-TILE-{key}',
                ouvrage=ouvrage,
            )
            _creer_releves(compteur, [-9, -8, -7.6, -7, -6, -7.6, -8.2])
            self.compteurs[key] = compteur

        for key in ('rupture_tete', 'rupture_tete_2', 'norme', 'rupture_aval'):
            seuil, _ = svc.recalculer_proposition(self.compteurs[key])
            svc.valider_seuil(seuil, None)

    def _render_context(self, query=''):
        from django.http import HttpResponse

        context = {}
        request = self.RequestFactory().get(
            '/organisations/compteurs/releves/' + (f'?{query}' if query else '')
        )
        request.user = self.staff
        request.session = {}

        original_serialize = vues._serialize_releve

        def serialize_with_classification(releve, downstream_data=None):
            row = original_serialize(releve, downstream_data=(releve.volume_aval, []))
            key = next(
                name for name, compteur in self.compteurs.items()
                if str(compteur.pk) == row['compteur_id']
            )
            row['classement'] = self.classements_par_compteur[key]
            row['classement_label'] = key
            row['seuil_valide'] = key != 'non_evaluable'
            return row

        def capture_render(_request, _template, template_context):
            context.update(template_context)
            return HttpResponse('ok')

        with self.mock.patch.object(
            vues, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()
        ), self.mock.patch.object(
            vues, '_selected_ouvrage_from_request', return_value=([], None)
        ), self.mock.patch.object(
            vues, '_get_downstream_measured_elements', return_value=([], [])
        ), self.mock.patch.object(
            vues, '_serialize_releve', side_effect=serialize_with_classification
        ), self.mock.patch.object(
            vues, 'render', side_effect=capture_render
        ), self.mock.patch(
            'django.contrib.messages.get_messages', return_value=[]
        ):
            response = vues.compteurs_releves_list(request)

        self.assertEqual(response.status_code, 200)
        return context

    def test_rupture_en_tete_est_le_filtre_initial_et_tuiles_comptent_le_perimetre(self):
        context = self._render_context()

        self.assertEqual(context['selected_classement'], sc.RUPTURE_TETE)
        self.assertEqual(
            {group['compteur_numero'] for group in context['grouped_releves']},
            {
                self.compteurs[key].numerocompteur
                for key, classement in self.classements_par_compteur.items()
                if classement == sc.RUPTURE_TETE
            },
        )
        self.assertEqual(context['stats']['classement_norme'], 7)
        self.assertEqual(context['stats']['classement_rupture_tete'], 14)
        self.assertEqual(context['stats']['classement_rupture_aval'], 7)
        self.assertEqual(context['stats']['classement_non_evaluable'], 7)
        self.assertEqual(context['stats']['classement_rupture_tete_compteurs'], 2)
        self.assertEqual(context['stats']['classement_rupture_tete_ouvrages'], 2)
        all_rows = [row for group in context['grouped_releves'] for row in group['rows']]
        self.assertEqual(len(all_rows), 14)
        self.assertEqual(sum(row['classement_selectionne'] for row in all_rows), 14)

    def test_tous_les_classements_et_le_filtre_sans_seuil_sont_interactifs(self):
        context = self._render_context('classement=tous')
        self.assertEqual(context['selected_classement'], '')
        self.assertEqual(len(context['grouped_releves']), 5)
        self.assertEqual(
            sum(
                row['classement_selectionne']
                for group in context['grouped_releves']
                for row in group['rows']
            ),
            0,
        )

        for classement in (sc.NORME, sc.RUPTURE_TETE, sc.RUPTURE_AVAL, sc.NON_EVALUABLE):
            with self.subTest(classement=classement):
                context = self._render_context(f'classement={classement}')
                compteurs_attendus = {
                    self.compteurs[key].numerocompteur
                    for key, classement_compteur in self.classements_par_compteur.items()
                    if classement_compteur == classement
                }
                self.assertEqual(
                    {group['compteur_numero'] for group in context['grouped_releves']},
                    compteurs_attendus,
                )
                all_rows = [
                    row for group in context['grouped_releves'] for row in group['rows']
                ]
                expected_rows = 7 * len(compteurs_attendus)
                self.assertEqual(len(all_rows), expected_rows)
                self.assertEqual(
                    sum(row['classement_selectionne'] for row in all_rows),
                    expected_rows,
                )

        context = self._render_context('sans_seuil=1')
        self.assertTrue(context['selected_sans_seuil_valide'])
        self.assertEqual(context['selected_classement'], '')
        self.assertEqual(
            [group['compteur_numero'] for group in context['grouped_releves']],
            ['CT-TILE-non_evaluable'],
        )

    def test_filtre_et_diagramme_par_categorie_de_suivi(self):
        context = self._render_context('classement=tous')
        stats = context['stats']
        # Chaque compteur est compte une seule fois dans une categorie de suivi
        self.assertEqual(
            stats['suivi_micro'] + stats['suivi_moyen'] + stats['suivi_gros'] + stats['suivi_inconnu'], 5
        )
        self.assertEqual(context['suivi_total'], 5)
        self.assertEqual(sum(seg['nb'] for seg in context['suivi_diagramme']), 5)
        # Diagramme de flux : suivi -> classement, chaque compteur une seule fois
        self.assertEqual(sum(r['n'] for r in context['suivi_flux']), 5)
        flux_par_classement = {}
        for ligne in context['suivi_flux']:
            flux_par_classement[ligne['classement']] = flux_par_classement.get(ligne['classement'], 0) + ligne['n']
        self.assertEqual(flux_par_classement[sc.RUPTURE_TETE], 2)
        self.assertEqual(flux_par_classement[sc.NORME], 1)
        self.assertEqual(flux_par_classement[sc.RUPTURE_AVAL], 1)
        self.assertEqual(flux_par_classement[sc.NON_EVALUABLE], 1)

        # Les 5 compteurs ont les memes releves : ils tombent dans la meme categorie
        cle = next(seg['cle'] for seg in context['suivi_diagramme'] if seg['nb'] == 5)
        context = self._render_context(f'classement=tous&suivi={cle}')
        self.assertEqual(context['selected_suivi'], cle)
        self.assertEqual(len(context['grouped_releves']), 5)

        autre = next(seg['cle'] for seg in context['suivi_diagramme'] if seg['cle'] != cle)
        context = self._render_context(f'classement=tous&suivi={autre}')
        self.assertEqual(len(context['grouped_releves']), 0)
        # Les compteurs ne dependent pas du filtre suivi
        self.assertEqual(context['suivi_total'], 5)

        context = self._render_context('classement=tous&suivi=nimporte')
        self.assertEqual(context['selected_suivi'], '')

    def test_tuile_filtre_aussi_la_vue_des_derniers_releves(self):
        context = self._render_context(
            f'classement={sc.RUPTURE_TETE}&vue_releves=derniers'
        )
        compteurs_attendus = {
            self.compteurs[key].numerocompteur
            for key, classement in self.classements_par_compteur.items()
            if classement == sc.RUPTURE_TETE
        }

        self.assertEqual(context['grouped_releves'], [])
        self.assertEqual(
            {row['compteur_numero'] for row in context['releves_rows']},
            compteurs_attendus,
        )
        self.assertTrue(all(row['classement_selectionne'] for row in context['releves_rows']))
