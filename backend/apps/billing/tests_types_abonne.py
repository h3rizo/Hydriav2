import importlib

from django.apps import apps as django_apps
from django.test import TestCase

from apps.billing import types_abonne as ta
from apps.billing.models import PointEau, TypePointEau



class ReglesTypesAbonneTests(TestCase):
    def test_compatibilite(self):
        self.assertIsNone(ta.erreur_abonne('Kiosque', 'Boutique'))
        self.assertIsNotNone(ta.erreur_abonne('BF', 'boutique'))
        self.assertIsNotNone(ta.erreur_abonne('Kiosque', 'institutionnel'))
        self.assertIsNone(ta.erreur_abonne('PMH', 'institutionnel'))
        self.assertIsNone(ta.erreur_abonne('Puits', 'public'))
        self.assertIsNotNone(ta.erreur_abonne('Puits', 'prive'))
        self.assertIsNone(ta.erreur_abonne('BP', None))

    def test_institutionnel_est_un_type_d_abonne(self):
        bf = TypePointEau.objects.create(nom_type='BF')
        pe = PointEau.objects.create(nomabonne='A', type_point_eau=bf, typeabonne='institutionnel')
        self.assertEqual(PointEau.objects.get(pk=pe.pk).typeabonne, 'institutionnel')
        self.assertFalse(hasattr(pe, 'estbranchementinstitutionnel'))


class AbonneObligatoireTests(TestCase):
    def test_validation_et_defaut(self):
        self.assertIsNotNone(ta.erreur_abonne('Kiosque', '', obligatoire=True))
        self.assertIsNotNone(ta.erreur_abonne('Branchement', None, obligatoire=True))
        self.assertIsNotNone(ta.erreur_abonne('Puits', None, obligatoire=True))

    def test_save_remplit_le_defaut(self):
        for nom, attendu in (('Kiosque', 'particulier'), ('BP', 'prive'), ('BF', 'public'), ('PMH', 'public')):
            t = TypePointEau.objects.create(nom_type=nom)
            pe = PointEau.objects.create(nomabonne=nom, type_point_eau=t)
            self.assertEqual(PointEau.objects.get(pk=pe.pk).typeabonne, attendu)
        for nom in ('Puits', 'Potentiel'):
            pe = PointEau.objects.create(nomabonne=nom, type_point_eau=TypePointEau.objects.create(nom_type=nom))
            self.assertEqual(PointEau.objects.get(pk=pe.pk).typeabonne, 'public')


class FusionBfBpTests(TestCase):
    def test_fusion_et_reclassement(self):
        m = importlib.import_module('apps.billing.migrations.0086_fusion_bf_bp_branchement')
        bf, bp = TypePointEau.objects.create(nom_type='BF'), TypePointEau.objects.create(nom_type='BP')
        a = PointEau.objects.create(nomabonne='a', type_point_eau=bf, typeabonne='public')
        b = PointEau.objects.create(nomabonne='b', type_point_eau=bp, typeabonne='prive')
        c = PointEau.objects.create(nomabonne='c', type_point_eau=bp, typeabonne='institutionnel')
        d = PointEau.objects.create(nomabonne='d', type_point_eau=bf, typeabonne='institutionnel', tarifforfaitaire=37500)
        m.fusionner_bf_bp(django_apps, None)
        branchement = TypePointEau.objects.get(nom_type='Branchement')
        self.assertEqual(branchement.pk, bf.pk)
        self.assertFalse(TypePointEau.objects.get(pk=bp.pk).actif)
        for p in (a, b, c, d):
            self.assertEqual(PointEau.objects.get(pk=p.pk).type_point_eau_id, branchement.pk)
        legacy = lambda p: ta.nom_legacy('Branchement', p.typeabonne, p.tarifforfaitaire)
        self.assertEqual([legacy(PointEau.objects.get(pk=p.pk)) for p in (a, b, c, d)], ['BF', 'BP', 'BP', 'BF'])
        # filtres ORM : mêmes résultats
        self.assertEqual(set(PointEau.objects.filter(ta.q_legacy('BP')).values_list('nomabonne', flat=True)), {'b', 'c'})
        self.assertEqual(set(PointEau.objects.filter(ta.q_legacy('BF')).values_list('nomabonne', flat=True)), {'a', 'd'})
        self.assertEqual(
            dict(PointEau.objects.annotate(n=ta.case_nom_legacy()).values_list('nomabonne', 'n')),
            {'a': 'BF', 'b': 'BP', 'c': 'BP', 'd': 'BF'})


class VentilationAbonneTests(TestCase):
    """Branchements et PMH ventilés par type d'abonné (export ouvrages, stats par commune du dashboard)."""

    def test_categorie(self):
        self.assertEqual(ta.categorie_ventilation('Branchement', 'prive'), 'branchement_prive')
        self.assertEqual(ta.categorie_ventilation(' BP ', 'Institutionnel'), 'branchement_institutionnel')
        self.assertEqual(ta.categorie_ventilation('BF', 'public'), 'branchement_public')
        self.assertEqual(ta.categorie_ventilation('PMH', 'public'), 'pmh_public')
        self.assertEqual(ta.categorie_ventilation('PMH', 'institutionnel'), 'pmh_institutionnel')
        self.assertIsNone(ta.categorie_ventilation('Branchement', None))
        self.assertIsNone(ta.categorie_ventilation('Kiosque', 'boutique'))
        self.assertIsNone(ta.categorie_ventilation('Puits', 'public'))

    def test_filtre_orm_identique(self):
        branchement = TypePointEau.objects.create(nom_type='Branchement')
        pmh = TypePointEau.objects.create(nom_type='PMH')
        kiosque = TypePointEau.objects.create(nom_type='Kiosque')
        for nom, t, abonne in (('b1', branchement, 'prive'), ('b2', branchement, 'public'),
                               ('b3', branchement, 'institutionnel'), ('p1', pmh, 'public'),
                               ('p2', pmh, 'institutionnel'), ('k1', kiosque, 'boutique')):
            PointEau.objects.create(nomabonne=nom, type_point_eau=t, typeabonne=abonne)
        for cle, *_reste in ta.VENTILATION_ABONNE:
            attendus = {
                p.nomabonne for p in PointEau.objects.select_related('type_point_eau')
                if ta.categorie_ventilation(p.type_point_eau.nom_type, p.typeabonne) == cle
            }
            self.assertEqual(len(attendus), 1, cle)
            self.assertEqual(
                set(PointEau.objects.filter(ta.q_ventilation(cle)).values_list('nomabonne', flat=True)), attendus)


class TarifSelonTypeAbonneTests(TestCase):
    def test_migration_copie_institutionnel_et_property(self):
        from apps.billing.models import TarifVolumetrique
        from apps.organization.models import Ouvrage, TypeOuvrage
        o = Ouvrage.objects.create(nom_ouvrage='O', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        t = TypePointEau.objects.create(nom_type='Branchement')
        ordinaire = TarifVolumetrique.objects.create(ouvrage=o, type_point_eau=t, prixabonnement=1000)
        inst = TarifVolumetrique.objects.create(ouvrage=o, type_point_eau=t, prixabonnement=500, typeabonne='institutionnel')
        self.assertFalse(ordinaire.institutionnel)
        self.assertTrue(inst.institutionnel)
        qs = TarifVolumetrique.objects.filter(ouvrage=o, type_point_eau=t, actif=True)
        self.assertEqual(qs.filter(typeabonne='institutionnel').first().pk, inst.pk)
        self.assertEqual(qs.filter(typeabonne__isnull=True).first().pk, ordinaire.pk)

    def test_validation_du_formulaire_de_tarif(self):
        from django.http import QueryDict
        from apps.organization.views import _typeabonne_tarif_depuis_post
        kiosque = TypePointEau.objects.create(nom_type='Kiosque')
        br = TypePointEau.objects.create(nom_type='Branchement')
        self.assertEqual(_typeabonne_tarif_depuis_post(QueryDict(f'type_point_eau={br.pk}&typeabonne=institutionnel')), ('institutionnel', None))
        self.assertEqual(_typeabonne_tarif_depuis_post(QueryDict(f'type_point_eau={br.pk}&institutionnel=on')), ('institutionnel', None))
        self.assertEqual(_typeabonne_tarif_depuis_post(QueryDict(f'type_point_eau={br.pk}')), (None, None))
        self.assertIsNotNone(_typeabonne_tarif_depuis_post(QueryDict(f'type_point_eau={kiosque.pk}&typeabonne=institutionnel'))[1])
        self.assertIsNotNone(_typeabonne_tarif_depuis_post(QueryDict('typeabonne=nimporte'))[1])


class SuiviCompteursLocalUuidTests(TestCase):
    """0092 répare les bases où 0091 a créé les tables sans local_uuid (cas du serveur)."""

    def _colonnes(self, table):
        from django.db import connection
        with connection.cursor() as c:
            c.execute("select column_name from information_schema.columns where table_name=%s", [table])
            return {r[0] for r in c.fetchall()}

    def test_la_migration_ajoute_la_colonne_manquante_et_reste_idempotente(self):
        from django.db import connection, migrations
        m = importlib.import_module('apps.billing.migrations.0092_local_uuid_suivi_compteurs')
        for table in m.TABLES:
            with connection.cursor() as c:
                c.execute(f'ALTER TABLE {table} DROP COLUMN IF EXISTS local_uuid')
            self.assertNotIn('local_uuid', self._colonnes(table))
        for _ in range(2):  # deuxième passage : rien à faire, sans erreur
            for op in m.Migration.operations:
                with connection.cursor() as c:
                    c.execute(op.sql)
        for table in m.TABLES:
            self.assertIn('local_uuid', self._colonnes(table))
        # le modèle fonctionne de nouveau avec local_uuid
        import uuid
        from apps.billing.models import EtalonnageCompteur
        t = TypePointEau.objects.create(nom_type='Branchement')
        pe = PointEau.objects.create(nomabonne='X', type_point_eau=t, typeabonne='prive')
        u = uuid.uuid4()
        EtalonnageCompteur.objects.create(point_eau=pe, date_etalonnage='2026-10-25', index_mesure=10, volume_etalon=9, local_uuid=u)
        self.assertTrue(EtalonnageCompteur.objects.filter(local_uuid=u).exists())


class EtalonnageSansCompteurTests(TestCase):
    """0093 : un étalonnage peut être enregistré pour un abonné sans compteur enregistré."""

    def test_la_migration_rend_le_compteur_facultatif(self):
        from django.db import connection
        from apps.billing.models import EtalonnageCompteur
        m = importlib.import_module('apps.billing.migrations.0093_etalonnage_compteur_facultatif')
        with connection.cursor() as c:  # état du serveur avant correction
            c.execute('ALTER TABLE etalonnages_compteurs ALTER COLUMN compteur_id SET NOT NULL')
            for _ in range(2):  # idempotent
                c.execute(m.SQL)
        t = TypePointEau.objects.create(nom_type='Branchement')
        pe = PointEau.objects.create(nomabonne='Sans compteur', type_point_eau=t, typeabonne='prive')
        e = EtalonnageCompteur.objects.create(point_eau=pe, compteur=None, date_etalonnage='2026-10-25',
                                              index_mesure=12.5, volume_etalon=12)
        self.assertIsNone(EtalonnageCompteur.objects.get(pk=e.pk).compteur_id)
