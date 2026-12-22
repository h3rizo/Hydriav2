import json
import json
import re
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from diamex_access_fournisseurs import assurer_fournisseur


class FakeColumn:
    def __init__(self, name, type_name):
        self.column_name = name
        self.type_name = type_name


class FakeConnection:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


class FakeCursor:
    """Petit double de curseur pyodbc pour tester la logique sans Access."""

    def __init__(self, tables, rows_by_table, columns_by_table=None):
        self.table_names = tables
        self.rows_by_table = rows_by_table
        self.columns_by_table = columns_by_table or {}
        self.inserts = []
        self.selected_rows = []

    def tables(self, tableType=None):
        return [SimpleNamespace(table_name=name) for name in self.table_names]

    def columns(self, table=None):
        if table in self.columns_by_table:
            return self.columns_by_table[table]
        if table == 'Tiers':
            return [
                FakeColumn('Code', 'INTEGER'),
                FakeColumn('Description', 'VARCHAR'),
            ]
        return [FakeColumn('Code', 'INTEGER'), FakeColumn('Nom', 'VARCHAR')]

    def execute(self, sql, params=None):
        match = re.search(r'FROM \[([^\]]+)\]', sql)
        table = match.group(1) if match else None
        if sql.startswith('SELECT'):
            self.selected_rows = list(self.rows_by_table.get(table, []))
        elif sql.startswith('INSERT'):
            self.inserts.append((sql, params))
        return self

    def fetchall(self):
        return self.selected_rows


class CursorTiersLie(FakeCursor):
    """Tiers est une table liee : absente du catalogue, lisible par requete."""

    def __init__(self, rows):
        super().__init__(['DATA'], {'Tiers': rows})
        self.description = None

    def execute(self, sql, params=None):
        if sql.startswith('SELECT * FROM [Tiers] WHERE 1=0'):
            self.description = [('Code', int), ('Description', str), ('Type', str),
                                ('AdresseFournisseur', str), ('VilleFournisseur', str),
                                ('PaysFournisseur', str)]
            self.selected_rows = []
            return self
        return super().execute(sql, params)


class AccessTiersLieTests(SimpleTestCase):
    def test_tiers_lie_hors_catalogue_est_trouve(self):
        cursor = CursorTiersLie([(295, 'STATION TOTAL')])
        result = assurer_fournisseur(cursor, code='295', nom='STATION TOTAL')
        self.assertFalse(result['created'])
        self.assertEqual(result['table'], 'Tiers')

    def test_tiers_lie_creation(self):
        cursor = CursorTiersLie([])
        result = assurer_fournisseur(cursor, code='5231', nom='FANAZAVA Franklyn', adresse='Vavatenina')
        self.assertTrue(result['created'])
        sql, params = cursor.inserts[0]
        self.assertIn('[Tiers]', sql)
        self.assertEqual(params[:2], (5231, 'FANAZAVA Franklyn'))

    def test_erreur_liste_les_tables_vues(self):
        cursor = FakeCursor(['DATA', 'Journaux'], {}, columns_by_table={
            'DATA': [FakeColumn('Rec', 'INTEGER')], 'Journaux': [FakeColumn('Jnl', 'VARCHAR')]})
        with self.assertRaisesMessage(ValueError, 'tables vues : DATA, Journaux'):
            assurer_fournisseur(cursor, code='1', nom='X')


class AccessFournisseursTests(SimpleTestCase):
    def test_code_existant_avec_zeros_est_reutilise(self):
        cursor = FakeCursor(
            ['DATA', 'Tiers'],
            {'Tiers': [(103, 'Abonné existant')]},
        )
        connection = FakeConnection()

        result = assurer_fournisseur(
            cursor, code='00103', nom='Nom différent', conn=connection)

        self.assertEqual(result['code'], 103)
        self.assertFalse(result['created'])
        self.assertEqual(result['table'], 'Tiers')
        self.assertEqual(cursor.inserts, [])
        self.assertEqual(connection.commits, 0)

    def test_fournisseur_absent_est_cree_dans_table_dynamique(self):
        cursor = FakeCursor(
            ['DATA', 'Fournisseurs Abonnes'],
            {'Fournisseurs Abonnes': []},
        )
        connection = FakeConnection()

        result = assurer_fournisseur(
            cursor, code='104', nom='Nouvel abonné', conn=connection)

        self.assertTrue(result['created'])
        self.assertEqual(result['code'], 104)
        self.assertEqual(result['table'], 'Fournisseurs Abonnes')
        self.assertEqual(len(cursor.inserts), 1)
        sql, params = cursor.inserts[0]
        self.assertIn('[Fournisseurs Abonnes]', sql)
        self.assertIn('[Code]', sql)
        self.assertIn('[Nom]', sql)
        self.assertEqual(params, (104, 'Nouvel abonné'))
        self.assertEqual(connection.commits, 1)

    def test_nom_seul_est_refuse_pour_ne_pas_inventer_un_code_access(self):
        cursor = FakeCursor(
            ['DATA', 'Fournisseur'],
            {'Fournisseur': [(107, 'Abonné existant')]},
        )
        with self.assertRaisesMessage(ValueError, 'IDXLS'):
            assurer_fournisseur(cursor, nom='Abonné existant')
        self.assertEqual(cursor.inserts, [])

    def test_tiers_est_prioritaire_et_recoit_tous_les_champs(self):
        tiers_columns = [
            FakeColumn('Code', 'INTEGER'),
            FakeColumn('Description', 'VARCHAR'),
            FakeColumn('Type', 'VARCHAR'),
            FakeColumn('AdresseFournisseur', 'VARCHAR'),
            FakeColumn('VilleFournisseur', 'VARCHAR'),
            FakeColumn('PaysFournisseur', 'VARCHAR'),
        ]
        cursor = FakeCursor(
            ['Fournisseurs Abonnes', 'Tiers'],
            {
                'Fournisseurs Abonnes': [(104, 'Ancien fournisseur')],
                'Tiers': [],
            },
            columns_by_table={'Tiers': tiers_columns},
        )
        connection = FakeConnection()

        result = assurer_fournisseur(
            cursor,
            code='104',
            nom='Nouvel abonné',
            adresse='Rue des Laends',
            ville='Antsiranana',
            pays='Madagascar',
            conn=connection,
        )

        self.assertTrue(result['created'])
        self.assertEqual(result['table'], 'Tiers')
        self.assertEqual(len(cursor.inserts), 1)
        sql, params = cursor.inserts[0]
        self.assertIn('[Tiers]', sql)
        for column in (
            '[Code]', '[Description]', '[Type]', '[AdresseFournisseur]',
            '[VilleFournisseur]', '[PaysFournisseur]',
        ):
            self.assertIn(column, sql)
        self.assertEqual(
            params,
            (104, 'Nouvel abonné', 'Type2', 'Rue des Laends', 'Antsiranana', 'Madagascar'),
        )
        self.assertEqual(connection.commits, 1)

    def test_tiers_sans_colonnes_obligatoires_signale_une_erreur(self):
        cursor = FakeCursor(['Tiers'], {'Tiers': []})
        with self.assertRaisesMessage(ValueError, 'Colonne Type introuvable'):
            assurer_fournisseur(cursor, code='104', nom='Nouvel abonné')
        self.assertEqual(cursor.inserts, [])

    def test_metadonnees_saisie_sont_transmises_sans_purchase(self):
        from apps.accounting.views_export_access import _fournisseur_export_data

        transaction = SimpleNamespace(
            notes=json.dumps({
                'fournisseur_code': '123',
                'fournisseur_nom': 'Abonné sans achat',
            }),
            fournisseur=None,
        )
        self.assertEqual(
            _fournisseur_export_data(transaction),
            {'code': '123', 'nom': 'Abonné sans achat'},
        )


class FournisseurDetailsTests(TestCase):
    def test_details_hydria_sont_repris_pour_export_access(self):
        from apps.accounting.views_export_access import (
            _fournisseur_export_data,
            _fournisseur_export_data_complet,
        )
        from apps.billing.models import (
            AdresseFournisseur,
            AdresseFournisseurDistrict,
            Fournisseur,
        )
        from apps.geography.models import District, Region

        region = Region.objects.create(nom_region='Region test Access')
        district = District.objects.create(nom_district='Antsiranana', region=region)
        adresse = AdresseFournisseur.objects.create(adresse='Rue des Laends')
        AdresseFournisseurDistrict.objects.create(
            adresse=adresse.adresse,
            adresse_fournisseur=adresse,
            district=district,
        )
        fournisseur = Fournisseur.objects.create(
            idxls=123456,
            nom_fournisseur='Fournisseur Access test',
            adresse_fournisseur=adresse,
        )

        with_link = SimpleNamespace(
            fournisseur=fournisseur,
            notes=json.dumps({
                'fournisseur_code': '999999',
                'fournisseur_nom': 'Ancien nom Access',
            }),
        )
        data = _fournisseur_export_data(with_link)
        self.assertEqual(data['code'], 123456)
        self.assertEqual(data['nom'], 'Fournisseur Access test')
        self.assertEqual(data['adresse'], 'Rue des Laends')
        self.assertEqual(data['ville'], 'Antsiranana')
        self.assertEqual(data['pays'], 'Madagascar')
        self.assertEqual(data['type'], 'Type2')

        without_link = SimpleNamespace(
            fournisseur=None,
            notes=json.dumps({
                'fournisseur_code': '999999',
                'fournisseur_nom': 'Fournisseur Access test',
            }),
        )
        complete = _fournisseur_export_data_complet(without_link)
        self.assertEqual(complete['code'], 123456)
        self.assertEqual(complete['adresse'], 'Rue des Laends')
        self.assertEqual(complete['ville'], 'Antsiranana')
        self.assertEqual(complete['pays'], 'Madagascar')
        self.assertEqual(complete['type'], 'Type2')

    def test_fournisseur_sans_correspondance_hydria_est_refuse(self):
        from apps.accounting.views_export_access import _fournisseur_export_data_complet

        transaction = SimpleNamespace(
            fournisseur=None,
            notes=json.dumps({
                'fournisseur_code': '999999',
                'fournisseur_nom': 'Fournisseur inconnu Hydria',
            }),
        )
        with self.assertRaisesMessage(ValueError, 'Hydria'):
            _fournisseur_export_data_complet(transaction)
