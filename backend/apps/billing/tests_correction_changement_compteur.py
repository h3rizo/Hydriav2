"""Correction d'un changement de compteur abonne mal saisi (page Releves, Directeurs)."""
import json
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing import views_releves
from apps.billing.models import ChangementCompteurAbonne, CompteurAbonne, PointEau, Releve
from apps.billing.services_changement_compteur import (
    ChangementCompteurError, corriger_changement_compteur_abonne, remplacer_compteur_abonne,
)
from apps.billing.services_compteurs_abonnes import build_consumption_segments, save_consumption_segments
from apps.organization.models import Ouvrage, TypeOuvrage


class CorrectionChangementCompteurTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('directeur', password='x')
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Ouvrage', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        self.point = PointEau.objects.create(nomabonne='Abonne A', ouvrage=self.ouvrage)
        ancien = CompteurAbonne.objects.create(
            point_eau=self.point, numero='OLD-1', date_installation=date(2025, 1, 1), index_initial=Decimal('0'))
        self.point.compteur_abonne_actuel = ancien
        self.point.save(update_fields=['compteur_abonne_actuel'])
        self.precedent = Releve.objects.create(
            point_eau=self.point, abonne='Abonne A', datereleve=date(2026, 9, 5), ancienindex=0, nouvelindex=40,
            consommation=40, compteur_abonne=ancien)
        # Saisie erronee : retrait 52 au lieu de 45, index initial 5 au lieu de 0, numero NEW-l au lieu de NEW-1
        self.changement, _, _ = remplacer_compteur_abonne(
            user=self.user, allowed_ouvrage_ids=[self.ouvrage.id], point_eau_id=self.point.id,
            date_changement=date(2026, 10, 2), nouveau_numero='NEW-l', ancien_numero='OLD-1',
            index_initial_nouveau=Decimal('5'), index_retrait=Decimal('52'), estimation=None,
            motif='defectueux', explication='Compteur bloque', illisible=False)
        self.client = Client()
        self.client.force_login(self.user)
        patcher = mock.patch.object(views_releves, '_get_allowed_ouvrage_ids', return_value=[self.ouvrage.id])
        patcher.start()
        self.addCleanup(patcher.stop)

    def corriger(self, **extra):
        valeurs = dict(
            user=self.user, allowed_ouvrage_ids=[self.ouvrage.id], changement_id=self.changement.id,
            date_changement=date(2026, 10, 2), ancien_numero='OLD-1', nouveau_numero='NEW-1',
            index_retrait=Decimal('45'), index_initial_nouveau=Decimal('0'), estimation=None,
            motif='defectueux', explication='', illisible=False, motif_correction='Erreur de saisie')
        valeurs.update(extra)
        return corriger_changement_compteur_abonne(**valeurs)

    def facturer(self, nouvel_index=20):
        self.point.refresh_from_db()
        calcul = build_consumption_segments(self.point, self.precedent, date(2026, 10, 31), Decimal(nouvel_index))
        releve = Releve.objects.create(
            point_eau=self.point, abonne='Abonne A', datereleve=date(2026, 10, 31),
            ancienindex=float(calcul['ancien_index']), nouvelindex=nouvel_index,
            consommation=float(calcul['volume_total']), volume_facture=float(calcul['volume_total']),
            montant=Decimal('9900'), compteur_abonne=calcul['compteur'], origine_calcul='multi_compteur')
        save_consumption_segments(releve, calcul)
        return releve

    def test_correction_avant_facturation(self):
        changement, releve = self.corriger()
        self.assertIsNone(releve)
        changement.refresh_from_db()
        self.assertEqual((changement.index_retrait, changement.index_initial_nouveau), (Decimal('45'), Decimal('0')))
        self.assertEqual(changement.volume_ancien, Decimal('5'))
        self.assertIn('[CORRECTION', changement.explication)
        self.assertIn('Index de retrait 52 -> 45', changement.explication)
        self.assertTrue(changement.explication.startswith('Compteur bloque'))
        ancien = CompteurAbonne.objects.get(numero='OLD-1')
        nouveau = CompteurAbonne.objects.get(numero='NEW-1')
        self.assertEqual(ancien.index_retrait, Decimal('45'))
        self.assertEqual(nouveau.index_initial, Decimal('0'))
        self.point.refresh_from_db()
        self.assertEqual(self.point.compteur_abonne_actuel_id, nouveau.id)
        # Le prochain releve utilise les valeurs corrigees : 5 + 20
        self.assertEqual(self.facturer().consommation, 25)

    def test_correction_recalcule_la_facture_non_imprimee(self):
        releve = self.facturer()
        self.assertEqual(releve.consommation, 27)  # 12 + 15 avec les valeurs erronees
        _, recalcule = self.corriger()
        releve.refresh_from_db()
        self.assertEqual(recalcule.id, releve.id)
        self.assertEqual((releve.ancienindex, releve.consommation, releve.volume_facture), (0, 25, 25))
        self.assertIsNone(releve.montant)
        volumes = list(releve.segments_consommation.order_by('ordre').values_list('volume', flat=True))
        self.assertEqual(volumes, [Decimal('5'), Decimal('20')])

    def test_facture_imprimee_bloque_la_correction(self):
        releve = self.facturer()
        Releve.objects.filter(pk=releve.pk).update(facture_imprimee=True)
        with self.assertRaises(ChangementCompteurError) as ctx:
            self.corriger()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ChangementCompteurAbonne.objects.get().index_retrait, Decimal('52'))

    def test_regles(self):
        with self.assertRaises(ChangementCompteurError):
            self.corriger(motif_correction='')
        with self.assertRaises(ChangementCompteurError):
            self.corriger(date_changement=date(2026, 9, 1))  # avant le releve precedent
        with self.assertRaises(ChangementCompteurError):
            self.corriger(nouveau_numero='old-1')
        with self.assertRaises(Exception):
            self.corriger(index_retrait=Decimal('30'))  # inferieur au dernier index connu (40)
        changement, _ = self.corriger(illisible=True, index_retrait=None, estimation=Decimal('7'))
        self.assertEqual(changement.volume_ancien, Decimal('7'))

    def test_api_liste_et_correction(self):
        url_liste = f'/facturation/api/changements-compteur-abonne/{self.point.id}/'
        reponse = self.client.get(url_liste, HTTP_HOST='www.hydria.mg')
        self.assertEqual(reponse.status_code, 200, reponse.content)
        item = reponse.json()['changements'][0]
        self.assertTrue(item['modifiable'])
        self.assertEqual(item['nouveau_numero'], 'NEW-l')

        url = f'/facturation/api/changement-compteur-abonne/{self.changement.id}/corriger/'
        corps = {'date_changement': '2026-10-02', 'ancien_numero': 'OLD-1', 'nouveau_numero': 'NEW-1',
                 'index_retrait': '45', 'index_initial_nouveau': '0', 'motif': 'defectueux',
                 'motif_correction': 'Erreur de saisie'}
        reponse = self.client.post(url, json.dumps(corps), content_type='application/json', HTTP_HOST='www.hydria.mg')
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(reponse.json()['changement']['index_retrait'], 45.0)

        agent = get_user_model().objects.create_user('agent', password='x')
        self.client.force_login(agent)
        self.assertEqual(self.client.get(url_liste, HTTP_HOST='www.hydria.mg').status_code, 403)
