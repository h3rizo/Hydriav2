"""Refonte du planning, phase 5 : registre des activités et liens activite_id."""
import uuid
from datetime import datetime, timedelta

import pytz
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from apps.employees.models import Employe
from apps.organization.models import Base, Organisation
from apps.planning.models import ActiviteRegistre, HorsOuvrage, SuiviOuvrage

TZ = pytz.timezone('Indian/Antananarivo')

# (table, colonne, table référencée, règle attendue : r = RESTRICT, c = CASCADE, n = SET NULL)
LIENS_ATTENDUS = [
    ('planningdetails', 'activite_id', 'activite_registre', 'r'),
    ('bons_livraison', 'activite_id', 'activite_registre', 'r'),
    ('paiements_forfaitaires', 'recouvrement_id', 'activites_recouvrement', 'r'),  # lot 2
    ('planning_pieces', 'activite_id', 'activite_registre', 'c'),
    ('messaging_relances_reparations', 'activite_id', 'activite_registre', 'c'),
    ('indemnites', 'activite_id', 'activite_registre', 'n'),
    ('pointages_gps', 'activite_id', 'activite_registre', 'n'),
    ('recuperations', 'activite_travail_id', 'activite_registre', 'n'),
    ('recuperations', 'activite_recup_id', 'activite_registre', 'n'),
    ('actions_correctives', 'activite_generee_id', 'activite_registre', 'n'),
    ('fiches_stock', 'bon_livraison_id', 'bons_livraison', 'n'),
]


def journee(y, m, d):
    debut = TZ.localize(datetime(y, m, d))
    return {'date_debut': debut, 'date_fin': debut + timedelta(days=1)}


class RegistreActivitesTests(TestCase):
    def setUp(self):
        base = Base.objects.create(nom_base='Base Liens',
                                   organisation=Organisation.objects.create(nom_organisation='Org Liens'))
        self.agent = Employe.objects.create(nom_employe='Agent Liens', nom='Liens', surnom='LIE', base=base)

    def test_activite_inscrite_puis_retiree_du_registre(self):
        act = SuiviOuvrage.objects.create(employe=self.agent, **journee(2025, 3, 1))
        self.assertEqual(ActiviteRegistre.objects.get(id=act.id).activite_table, 'activites_suivi_ouvrage')
        act.delete()
        self.assertFalse(ActiviteRegistre.objects.filter(id=act.id).exists())

    def test_meme_uuid_dans_deux_tables_refuse(self):
        uid = uuid.uuid4()
        SuiviOuvrage.objects.create(id=uid, employe=self.agent, **journee(2025, 3, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            HorsOuvrage.objects.create(id=uid, employe=self.agent, **journee(2025, 3, 2))

    def test_regles_de_suppression_en_base(self):
        with connection.cursor() as c:
            for table, col, ref, regle in LIENS_ATTENDUS:
                c.execute("""SELECT confdeltype, confrelid::regclass::text FROM pg_constraint
                              WHERE conrelid = %s::regclass AND contype = 'f'
                                AND conkey = ARRAY[(SELECT attnum FROM pg_attribute
                                                     WHERE attrelid = %s::regclass AND attname = %s)]::smallint[]""",
                          [table, table, col])
                rows = c.fetchall()
                self.assertEqual(rows, [(regle, ref)], f'{table}.{col}')

    def _indemnite(self, activite_id):
        uid = str(uuid.uuid4())
        with connection.cursor() as c:
            c.execute("INSERT INTO indemnites (id, indemnite_type, indemnite_amount, indemnite_date, indemnite_status, "
                      "created_at, updated_at, employee_id, activite_id) VALUES (%s, 'test', 0, '2025-03-01', 'test', "
                      "now(), now(), %s, %s)", [uid, str(self.agent.id), activite_id])
        return uid

    def test_lien_vers_activite_inexistante_refuse(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            with connection.cursor() as c:
                c.execute("SET CONSTRAINTS ALL IMMEDIATE")
            self._indemnite(str(uuid.uuid4()))

    def test_suppression_activite_detache_les_indemnites(self):
        act = HorsOuvrage.objects.create(employe=self.agent, **journee(2025, 3, 1))
        uid = self._indemnite(str(act.id))
        act.delete()
        with connection.cursor() as c:
            c.execute("SELECT activite_id FROM indemnites WHERE id = %s", [uid])
            self.assertEqual(c.fetchone(), (None,))
