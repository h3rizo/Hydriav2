"""Refonte du planning, lot 2 : paiements forfaitaires reliés au recouvrement (reclasser_recouvrements)."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytz
from django.db import connection
from django.test import TestCase

from apps.billing.models import PaiementForfaitaire, PointEau, TypePointEau
from apps.employees.models import Employe, FichePoste
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage
from apps.planning.management.commands.reclasser_recouvrements import reclasser
from apps.planning.models import (ActiviteEmploye, ActiviteRegistre, Recouvrement, Reparation, SuiviOuvrage,
                                  TypeActivite)

TZ = pytz.timezone('Indian/Antananarivo')


def jour(d):
    debut = TZ.localize(datetime(d.year, d.month, d.day))
    return debut, debut + timedelta(days=1)


def _anciennes_colonnes():
    """La commande sert à la migration de production (avant le lot 8) : elle lit planning_id."""
    with connection.cursor() as c:
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'paiements_forfaitaires' "
                  "AND column_name = 'planning_id'")
        return c.fetchone() is not None


class ReclasserRecouvrementsTests(TestCase):
    def setUp(self):
        if not _anciennes_colonnes():
            self.skipTest("colonne paiements_forfaitaires.planning_id retirée (lot 8) : commande de migration seulement")

    @classmethod
    def setUpTestData(cls):
        base = Base.objects.create(nom_base='Base L2', organisation=Organisation.objects.create(nom_organisation='Org L2'))
        cls.agent = Employe.objects.create(nom_employe='Agent L2', nom='L2', surnom='LDX', base=base)
        cls.aide = Employe.objects.create(nom_employe='Aide L2', nom='Aide', surnom='AID', base=base)
        cls.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage L2', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        cls.point = PointEau.objects.create(type_point_eau=TypePointEau.objects.create(nom_type='BF L2'),
                                            ouvrage=cls.ouvrage)
        t = TypeActivite.objects.create(nomtype='Recouvrement L2')
        cls.collecte = FichePoste.objects.create(type_activites=t, tache='Collecte des paiements forfaitaires', description='-')

    def _paiement(self, activite_id, d):
        """Paiement relié par planning_id, comme les données migrées (ligne plannings au même UUID)."""
        with connection.cursor() as c:
            c.execute("INSERT INTO plannings (id, date, prevu_matinee, prevu_apres_midi, prevu_nuitee) "
                      "VALUES (%s, %s, false, false, false) ON CONFLICT DO NOTHING",
                      [activite_id, TZ.localize(datetime(d.year, d.month, d.day))])
        p = PaiementForfaitaire.objects.create(point_eau=self.point, date_facture=d, quantite=1,
                                               prix_unitaire=Decimal('1000'), montant=Decimal('1000'))
        with connection.cursor() as c:
            c.execute("UPDATE paiements_forfaitaires SET planning_id = %s WHERE id = %s", [activite_id, p.id])
            c.execute("UPDATE paiements_forfaitaires SET recouvrement_id = NULL WHERE id = %s", [p.id])
        return p

    def test_suivi_reclasse_en_recouvrement_meme_uuid(self):
        d, f = jour(date(2025, 3, 2))
        suivi = SuiviOuvrage.objects.create(employe=self.agent, ouvrage=self.ouvrage, date_debut=d, date_fin=f,
                                            statut='termine', remarque='Visite')
        ActiviteEmploye.objects.create(activite_table='activites_suivi_ouvrage', activite_id=suivi.id,
                                       employe=self.aide, role='participant')
        p = self._paiement(suivi.id, date(2025, 3, 2))
        with connection.cursor() as c:
            st = reclasser(c)
        self.assertEqual(st['deplacees'], {'activites_suivi_ouvrage': 1})
        self.assertFalse(SuiviOuvrage.objects.filter(id=suivi.id).exists())
        rec = Recouvrement.objects.get(id=suivi.id)
        self.assertTrue(rec.remarque.startswith('Visite'))
        self.assertIn('Reclassé en recouvrement', rec.remarque)
        self.assertEqual(ActiviteRegistre.objects.get(id=suivi.id).activite_table, 'activites_recouvrement')
        self.assertEqual(set(ActiviteEmploye.objects.filter(activite_id=suivi.id).values_list('activite_table', 'employe_id', 'role')),
                         {('activites_recouvrement', self.agent.id, 'titulaire'), ('activites_recouvrement', self.aide.id, 'participant')})
        p.refresh_from_db()
        self.assertEqual(p.recouvrement_id, suivi.id)
        with connection.cursor() as c:  # idempotent
            self.assertEqual(reclasser(c)['paiements_relies'], 0)

    def test_reparation_dedoublee(self):
        d, f = jour(date(2025, 3, 3))
        rep = Reparation.objects.create(assigne_a=self.agent, ouvrage=self.ouvrage, date_debut_travaux=d, date_fin_travaux=f,
                                        date_prevue=date(2025, 3, 3), statut='validee', titre='Fuite')
        p = self._paiement(rep.id, date(2025, 3, 3))
        with connection.cursor() as c:
            st = reclasser(c)
        self.assertEqual((st['reparations'], st['recouvrements_crees']), (1, 1))
        self.assertTrue(Reparation.objects.filter(id=rep.id).exists())
        p.refresh_from_db()
        rec = Recouvrement.objects.get(id=p.recouvrement_id)
        self.assertNotEqual(rec.id, rep.id)
        self.assertEqual((rec.employe_id, rec.ouvrage_id, rec.date_debut, rec.statut, rec.fiche_poste_id),
                         (self.agent.id, self.ouvrage.id, d, 'termine', self.collecte.id))


class RegistreColonnesCommunesTests(TestCase):
    """Décision A : le registre recopie date, titulaire, ouvrage, statut... de chaque activité."""

    def test_colonnes_recopiees_et_tenues_a_jour(self):
        base = Base.objects.create(nom_base='Base RC', organisation=Organisation.objects.create(nom_organisation='Org RC'))
        agent = Employe.objects.create(nom_employe='Agent RC', nom='RC', surnom='RCX', base=base)
        ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage RC', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='PMH'))
        d, f = jour(date(2025, 1, 1))
        suivi = SuiviOuvrage.objects.create(employe=agent, ouvrage=ouvrage, date_debut=d, date_fin=f, statut='planifie')
        reg = ActiviteRegistre.objects.get(id=suivi.id)
        self.assertEqual((reg.date_debut, reg.date_fin, reg.employe_id, reg.ouvrage_id, reg.statut),
                         (d, f, agent.id, ouvrage.id, 'planifie'))
        suivi.statut, suivi.employe = 'termine', None
        suivi.save()
        reg.refresh_from_db()
        self.assertEqual((reg.statut, reg.employe_id), ('termine', None))
        rep = Reparation.objects.create(assigne_a=agent, ouvrage=ouvrage, date_debut_travaux=d, date_fin_travaux=f,
                                        date_prevue=date(2025, 1, 1), statut='validee', titre='Pompe')
        reg = ActiviteRegistre.objects.get(id=rep.id)
        self.assertEqual((reg.date_debut, reg.employe_id, reg.statut), (d, agent.id, 'termine'))
