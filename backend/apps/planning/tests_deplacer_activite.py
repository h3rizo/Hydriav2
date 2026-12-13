"""Changement de table d'une activité (fiche changée de catégorie), refonte lot 3."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytz
from django.db import transaction
from django.test import TestCase

from apps.billing.models import PaiementForfaitaire, PointEau, TypePointEau
from apps.employees.models import Employe, FichePoste
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.models import (ActiviteEmploye, ActiviteRegistre, Designation, EntretienOuvrage, PlanningDetail,
                                  Recouvrement, Reparation, TypeActivite)
from apps.planning.services_activites import ChangementDeTableImpossible, deplacer_objet

TZ = pytz.timezone('Indian/Antananarivo')


class DeplacerObjetTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base DT', organisation=Organisation.objects.create(nom_organisation='Org DT'))
        self.agent = Employe.objects.create(nom_employe='Agent DT', nom='DT', surnom='DTX', base=base)
        self.aide = Employe.objects.create(nom_employe='Aide DT', nom='Aide', surnom='ADT', base=base)
        self.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage DT', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='PMH'))
        self.fiche = FichePoste.objects.create(type_activites=TypeActivite.objects.create(nomtype='Rep DT'),
                                               tache='Changer la pompe', description='-')
        self.debut = TZ.localize(datetime(2025, 3, 4))

    def test_entretien_vers_reparation_garde_uuid_details_et_participants(self):
        e = EntretienOuvrage.objects.create(employe=self.agent, ouvrage=self.ouvrage, fiche_poste=self.fiche,
                                            date_debut=self.debut, date_fin=self.debut + timedelta(days=1),
                                            statut='termine', est_validee=True, remarque='Fuite')
        ActiviteEmploye.objects.create(activite_table='activites_entretien', activite_id=e.id, employe=self.aide,
                                       role='participant')
        d = PlanningDetail.objects.create(activite_id=e.id, designation=Designation.objects.create(nom='Joint DT'),
                                          quantity=1, pu=Decimal('1000'), montant=Decimal('1000'))
        with transaction.atomic():
            rep = deplacer_objet(e, 'reparations')
        self.assertIsInstance(rep, Reparation)
        self.assertEqual(rep.id, e.id)
        self.assertFalse(EntretienOuvrage.objects.filter(id=e.id).exists())
        rep.refresh_from_db()
        self.assertEqual((rep.assigne_a_id, rep.date_debut_travaux, rep.statut, rep.remarque, rep.date_prevue),
                         (self.agent.id, self.debut, 'validee', 'Fuite', date(2025, 3, 4)))
        self.assertEqual(ActiviteRegistre.objects.get(id=e.id).activite_table, 'reparations')
        self.assertEqual(set(ActiviteEmploye.objects.filter(activite_id=e.id).values_list('activite_table', 'employe_id', 'role')),
                         {('reparations', self.agent.id, 'titulaire'), ('reparations', self.aide.id, 'participant')})
        d.refresh_from_db()
        self.assertEqual(d.activite_id, e.id)

    def test_recouvrement_avec_paiement_refuse(self):
        r = Recouvrement.objects.create(employe=self.agent, ouvrage=self.ouvrage, date_debut=self.debut,
                                        date_fin=self.debut + timedelta(days=1), statut='en_cours')
        pe = PointEau.objects.create(type_point_eau=TypePointEau.objects.create(nom_type='BF DT'), ouvrage=self.ouvrage)
        PaiementForfaitaire.objects.create(point_eau=pe, recouvrement=r, date_facture=date(2025, 3, 4), quantite=1,
                                           prix_unitaire=Decimal('1000'), montant=Decimal('1000'))
        with self.assertRaises(ChangementDeTableImpossible):
            with transaction.atomic():
                deplacer_objet(r, 'activites_hors_ouvrage')
        self.assertTrue(Recouvrement.objects.filter(id=r.id).exists())
