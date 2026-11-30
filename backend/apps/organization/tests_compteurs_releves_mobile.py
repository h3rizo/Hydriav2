from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing.models import CompteurTete, ReleveCompteurTete
from apps.organization import views_compteurs_releves_mobile as mobile


def _ligne(volume_tete, ecart, jour=1):
    """Ligne déjà construite telle que la renvoie ``_ligne_releve`` (suffisante pour l'analyse)."""
    pct = abs(ecart) / volume_tete * 100 if volume_tete else 0
    severity = 'critical' if pct > 20 else 'investigate' if pct > 10 else 'good'
    return {'volume_tete': volume_tete, 'ecart_pourcentage': round(pct, 1), 'gravite': severity,
            'classement': 'rupture_tete' if pct > 10 else 'norme', 'exces_l_point_jour': None,
            'explication_requise': pct > 10}


class AnalyseReleveTeteTests(TestCase):
    def test_aucun_releve(self):
        self.assertEqual(mobile.analyser_releves_tete([])['constats'], [])

    def test_premier_releve_sans_comparaison(self):
        analyse = mobile.analyser_releves_tete([_ligne(100, 2)])
        self.assertIsNone(analyse['variation_moyenne'])
        self.assertIn('Premier relevé', analyse['constats'][-1]['texte'])

    def test_baisse_du_volume_de_tete_signalee(self):
        lignes = [_ligne(60, 2), _ligne(100, 2), _ligne(100, 2)]
        analyse = mobile.analyser_releves_tete(lignes)
        self.assertEqual(analyse['variation_moyenne'], -40.0)
        self.assertEqual(analyse['moyenne_volume_tete'], 100.0)
        self.assertTrue(any('baisse' in c['texte'] for c in analyse['constats']))

    def test_hausse_de_l_ecart_signalee(self):
        lignes = [_ligne(100, 18), _ligne(100, 3), _ligne(100, 3)]
        textes = ' '.join(c['texte'] for c in mobile.analyser_releves_tete(lignes)['constats'])
        self.assertIn("L'écart augmente", textes)

    def test_rupture_en_tete_formulee_comme_rupture(self):
        constat = mobile.analyser_releves_tete([_ligne(100, 25)])['constats'][0]
        self.assertEqual(constat['gravite'], 'critical')
        self.assertIn('Rupture', constat['texte'])

    def test_releves_stables_sans_alerte(self):
        lignes = [_ligne(100, 2), _ligne(98, 2), _ligne(102, 2)]
        gravites = {c['gravite'] for c in mobile.analyser_releves_tete(lignes)['constats']}
        self.assertEqual(gravites, {'good'})


class ApiCompteursTeteMobileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='x')
        self.client = Client()
        self.client.force_login(self.user)
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-1')
        index = Decimal('0')
        # Le premier relevé est le relevé d'initialisation, ignoré par l'analyse
        for mois, (volume, ecart) in enumerate([(0, 0), (100, 3), (100, 2), (55, 30)], start=1):
            ReleveCompteurTete.objects.create(
                compteur_tete=self.compteur, date_releve=date(2026, mois, 5), ancien_index=index,
                nouvel_index=index + volume, volume_tete=volume, volume_aval=volume - ecart,
                ecart_volume=ecart, nb_points_eau_aval=4)
            index += volume

    def _get(self):
        with mock.patch.object(mobile, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()):
            return self.client.get('/organisations/compteurs/releves/api/mobile/', HTTP_HOST='www.hydria.mg')

    def test_dernier_releve_compare_et_classe(self):
        reponse = self._get()
        self.assertEqual(reponse.status_code, 200)
        data = reponse.json()
        self.assertEqual(data['resume']['compteurs'], 1)
        compteur = data['compteurs'][0]
        self.assertEqual(len(compteur['releves']), 3)  # relevé d'initialisation exclu
        self.assertEqual(compteur['dernier']['date'], '2026-04-05')
        self.assertEqual(compteur['dernier']['gravite'], 'critical')
        self.assertEqual(data['resume']['anormaux'], 1)
        self.assertIn(compteur['dernier']['classement'], ('norme', 'rupture_tete', 'rupture_aval', 'non_evaluable'))
        self.assertTrue(compteur['dernier']['classement_libelle'])
        self.assertEqual(sum(data['resume'][k] for k in ('ruptures_tete', 'ruptures_aval', 'non_evaluables')) <= 1, True)
        self.assertIsNotNone(compteur['analyse']['variation_moyenne'])

    def test_authentification_obligatoire(self):
        reponse = Client().get('/organisations/compteurs/releves/api/mobile/', HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (401, 403, 302))


class ApiHistoriqueCompteurTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent2', password='x')
        self.client = Client()
        self.client.force_login(self.user)
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-H')
        index = Decimal('0')
        for mois, (volume, ecart) in enumerate([(0, 0), (100, 3), (100, 2), (55, 30)], start=1):
            ReleveCompteurTete.objects.create(
                compteur_tete=self.compteur, date_releve=date(2026, mois, 5), ancien_index=index,
                nouvel_index=index + volume, volume_tete=volume, volume_aval=volume - ecart,
                ecart_volume=ecart, nb_points_eau_aval=4)
            index += volume

    def _get(self, compteur_id):
        from apps.organization import views_compteurs_releves as vue
        with mock.patch.object(vue, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()):
            return self.client.get(
                f'/organisations/compteurs/releves/api/historique/{compteur_id}/', HTTP_HOST='www.hydria.mg')

    def test_historique_un_point_par_releve(self):
        reponse = self._get(self.compteur.id)
        self.assertEqual(reponse.status_code, 200)
        data = reponse.json()
        self.assertEqual(data['compteur'], 'CT-H')
        self.assertEqual(len(data['points']), 4)
        self.assertIn(data['groupe'], ('micro', 'stable', 'autre'))
        for point in data['points']:
            self.assertIn('classement', point)
            if point['min'] is not None:
                self.assertLessEqual(point['min'], point['max'])

    def test_compteur_inconnu_404(self):
        self.assertEqual(self._get('00000000-0000-0000-0000-000000000000').status_code, 404)


class ListeMultiSelectionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('chef', 'c@x.mg', 'x')
        self.client = Client()
        self.client.force_login(self.user)
        self.compteurs = [CompteurTete.objects.create(numerocompteur=f'CT-M{i}') for i in range(2)]

    def _get(self, query):
        from apps.organization import views_compteurs_releves as vue
        # Les compteurs de test n'ont pas d'ouvrage : on contourne le perimetre d'ouvrages autorises
        with mock.patch.object(vue, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()):
            return self.client.get('/organisations/compteurs/releves/' + query, HTTP_HOST='www.hydria.mg')

    def test_plusieurs_compteurs_dans_le_filtre(self):
        ids = ','.join(str(c.id) for c in self.compteurs)
        reponse = self._get(f'?compteur={ids}')
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(set(reponse.context['selected_compteur_ids']), {str(c.id) for c in self.compteurs})
        self.assertIn('etat_icone', reponse.context['compteurs_options'][0])

    def test_identifiants_invalides_ignores(self):
        reponse = self._get('?compteur=pas-un-uuid&ouvrages=xx,yy')
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.context['selected_compteur_ids'], [])
        self.assertEqual(reponse.context['selected_ouvrage_ids'], [])


class EnregistrerBandeCompteurTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('chef2', 'c2@x.mg', 'x')
        self.simple = get_user_model().objects.create_user('simple', password='x')
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-B')
        index = Decimal('0')
        for mois, (volume, ecart) in enumerate([(0, 0), (100, 3), (100, 2), (100, 4)], start=1):
            ReleveCompteurTete.objects.create(
                compteur_tete=self.compteur, date_releve=date(2026, mois, 5), ancien_index=index,
                nouvel_index=index + volume, volume_tete=volume, volume_aval=volume - ecart,
                ecart_volume=ecart, nb_points_eau_aval=4)
            index += volume

    def _post(self, user, **donnees):
        from apps.organization import views_compteurs_releves as vue
        client = Client()
        client.force_login(user)
        with mock.patch.object(vue, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()), \
                mock.patch.object(vue, '_get_downstream_breakdown', return_value=(Decimal('96'), [{}] * 4)):
            return client.post(
                f'/organisations/compteurs/releves/api/historique/{self.compteur.id}/bande/', donnees,
                HTTP_HOST='www.hydria.mg')

    def test_la_bande_saisie_est_celle_relue_dans_l_historique(self):
        from apps.organization import views_compteurs_releves as vue
        reponse = self._post(self.admin, min='10', max='30')
        self.assertEqual(reponse.status_code, 200, reponse.content)
        client = Client()
        client.force_login(self.admin)
        with mock.patch.object(vue, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()), \
                mock.patch.object(vue, '_get_downstream_breakdown', return_value=(Decimal('96'), [{}] * 4)):
            data = client.get(
                f'/organisations/compteurs/releves/api/historique/{self.compteur.id}/', HTTP_HOST='www.hydria.mg',
            ).json()
        dernier = data['points'][-1]
        self.assertAlmostEqual(dernier['min'], 10, delta=0.2)
        self.assertAlmostEqual(dernier['max'], 30, delta=0.2)
        self.assertTrue(data['peut_valider'])

    def test_max_inferieur_au_min_refuse(self):
        self.assertEqual(self._post(self.admin, min='30', max='10').status_code, 400)

    def test_reserve_aux_responsables(self):
        self.assertEqual(self._post(self.simple, min='10', max='30').status_code, 403)
