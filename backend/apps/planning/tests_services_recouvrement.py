"""Refonte du planning, phase 7a : recouvrement forfaitaire (activites_recouvrement)."""
import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.billing.models import ModaliteGestion, PaiementForfaitaire, PointEau, TypePointEau
from apps.employees.models import Employe
from apps.employees.models_evaluation import FichePoste
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.models import (
    ActiviteRegistre, Designation, PlanningDetail, Recouvrement, TypeDesignation,
)
from apps.planning.services_absences import inscrire_absences
from apps.planning.services_recouvrement import liens_detail, rattacher_paiement, recouvrement_du_jour, valider


class RecouvrementTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Rec',
                                   organisation=Organisation.objects.create(nom_organisation='Org Rec'))
        self.agent = Employe.objects.create(nom_employe='Agent R', nom='R', surnom='RR', base=base)
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Ouvrage Rec', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='Forage'))
        self.pe = PointEau.objects.create(
            nomabonne='Abonne', ouvrage=self.ouvrage, code_point_eau='BF-1', tarifforfaitaire=2000,
            type_point_eau=TypePointEau.objects.create(nom_type='Borne fontaine'))
        self.fiche = FichePoste.objects.create(tache='Collecte des paiements forfaitaires',
                                               categorie_activite='recouvrement')
        org = Organisation.objects.create(nom_organisation='Gest Rec', type_organisation=Organisation.TYPE_GESTIONNAIRE)
        ModaliteGestion.objects.create(ouvrage=self.ouvrage, type_gestion='privee', gestionnaire=org,
                                       date_debut=date(2025, 1, 1), modalitepaiement='forfaitaire')
        self.designation = Designation.objects.create(
            nom='Paiement forfaitaire', actif=True,
            type_designation=TypeDesignation.objects.create(**{self._champ_nom_type(): 'Recette'}))

    @staticmethod
    def _champ_nom_type():
        noms = [f.name for f in TypeDesignation._meta.fields if f.get_internal_type() == 'CharField']
        return noms[0]

    def test_creation_puis_reutilisation_du_jour(self):
        activite, cree = recouvrement_du_jour(self.pe, date(2031, 1, 1), self.fiche, self.agent)
        self.assertTrue(cree)
        rec = Recouvrement.objects.get(id=activite.id)
        self.assertEqual((rec.employe_id, rec.ouvrage_id, rec.statut), (self.agent.id, self.ouvrage.id, 'en_cours'))
        self.assertEqual(rec.date_debut.isoformat(), '2030-12-31T21:00:00+00:00')
        self.assertTrue(ActiviteRegistre.objects.filter(id=rec.id).exists())
        self.assertEqual(rec.fiche_poste_id, self.fiche.id)
        activite2, cree2 = recouvrement_du_jour(self.pe, date(2031, 1, 1), self.fiche, self.agent)
        self.assertEqual((activite2.id, cree2), (activite.id, False))

    def test_collecteur_absent_activite_sans_titulaire(self):
        inscrire_absences(self.agent, date(2031, 1, 2), date(2031, 1, 2), 'conge')
        activite, cree = recouvrement_du_jour(self.pe, date(2031, 1, 2), self.fiche, self.agent)
        rec = Recouvrement.objects.get(id=activite.id)
        self.assertIsNone(rec.employe_id)
        self.assertIn('absent ce jour', rec.remarque)

    def test_valider(self):
        activite, _ = recouvrement_du_jour(self.pe, date(2031, 1, 3), self.fiche, self.agent)
        self.assertTrue(valider(activite))
        self.assertTrue(Recouvrement.objects.get(id=activite.id).est_validee)
        self.assertTrue(activite.est_validee)
        self.assertFalse(valider(activite))

    def test_liens_paiement_et_detail(self):
        rec, _ = recouvrement_du_jour(self.pe, date(2031, 1, 4), self.fiche, self.agent)
        pf = PaiementForfaitaire(point_eau=self.pe, date_facture=date(2031, 1, 4), quantite=Decimal('1'),
                                 prix_unitaire=Decimal('2000'), montant=Decimal('2000'))
        rattacher_paiement(pf, rec)
        pf.save()
        pf.refresh_from_db()
        self.assertEqual(pf.recouvrement_id, rec.id)
        pd = PlanningDetail.objects.create(**liens_detail(rec), designation=self.designation, quantity=1, pu=2000,
                                           montant=2000, point_eau=self.pe)
        pd.refresh_from_db()
        self.assertEqual(pd.activite_id, rec.id)

    def test_api_creation_paiement(self):
        user = get_user_model().objects.create_superuser('admin_rec', 'a@example.invalid', 'x')
        self.client.force_login(user)
        r = self.client.post(reverse('billing:api_paiement_create'), json.dumps({
            'point_eau_id': str(self.pe.id), 'date_facture': '2031-02-01', 'quantite': 3,
            'employe_id': str(self.agent.id)}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        rec = Recouvrement.objects.get(id=data['planning_id'])
        self.assertEqual(rec.ouvrage_id, self.ouvrage.id)
        self.assertTrue(rec.est_validee)
        pf = PaiementForfaitaire.objects.get(id=data['paiement_id'])
        self.assertEqual(pf.recouvrement_id, rec.id)
        self.assertTrue(data['planning_detail_created'])
        self.assertTrue(PlanningDetail.objects.filter(activite_id=rec.id).exists())
