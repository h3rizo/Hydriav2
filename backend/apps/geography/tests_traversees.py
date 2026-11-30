from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.geography.models import Commune, District, Fokontany, LiaisonVillage, Region, Village
from apps.geography.models_routes import NoeudRoute, TronconRoute, VillageAccesRoute
from apps.geography.services import liaisons_routes, traversees
from apps.geography.services.reseau_routier import haversine_m, longueur_geodesique_m


def noeud(lon, lat):
    return NoeudRoute.objects.create(longitude=Decimal(str(lon)), latitude=Decimal(str(lat)))


def troncon(a, b, coords):
    return TronconRoute.objects.create(noeud_debut=a, noeud_fin=b, geometrie=coords, categorie='piste',
                                       longueur_m=longueur_geodesique_m(coords))


class TraverseesTests(TestCase):
    """Deux pistes parallèles séparées de ~530 m (une rivière), reliées seulement 10 km plus au nord."""

    def setUp(self):
        region = Region.objects.create(nom_region='R')
        district = District.objects.create(nom_district='D', region=region)
        commune = Commune.objects.create(nom_commune='C', district=district)
        self.fkt = Fokontany.objects.create(nom_fokontany='F', commune=commune)
        w1, w2 = noeud(47.00, -18.00), noeud(47.00, -17.90)
        e1, e2 = noeud(47.005, -18.00), noeud(47.005, -17.90)
        self.ouest = troncon(w1, w2, [[47.00, -18.00], [47.00, -17.90]])
        self.est = troncon(e1, e2, [[47.005, -18.00], [47.005, -17.90]])
        troncon(w2, e2, [[47.00, -17.90], [47.005, -17.90]])
        self.v1 = self.village('Ouest', 47.00, -17.99, self.ouest, 0.1)
        self.v2 = self.village('Est', 47.005, -17.99, self.est, 0.1)
        self.liaison = LiaisonVillage.objects.create(
            village_source=self.v1, village_cible=self.v2, route_statut='ok', distance_route_km=20.5)

    def village(self, nom, lon, lat, tr, fraction):
        v = Village.objects.create(nom_village=nom, fokontany=self.fkt,
                                   latitude=Decimal(str(lat)), longitude=Decimal(str(lon)))
        VillageAccesRoute.objects.create(village=v, troncon=tr, fraction=fraction, distance_m=0,
                                         longitude=Decimal(str(lon)), latitude=Decimal(str(lat)))
        return v

    def test_simulation_n_ecrit_rien(self):
        r = traversees.combler(dry_run=True)
        self.assertEqual(len(r['traversees']), 1)
        self.assertTrue(500 < r['traversees'][0]['ecart_m'] < 560)
        self.assertEqual(TronconRoute.objects.count(), 3)
        self.assertLess(r['liaisons'][0]['apres_km'], 1.0)
        self.assertGreater(r['liaisons'][0]['avant_km'], 19)

    def test_cree_la_traversee_une_seule_fois(self):
        r = traversees.combler()
        self.assertEqual(len(r['traversees']), 1)
        t = TronconRoute.objects.get(type_voie=traversees.TYPE_VOIE)
        self.assertEqual((t.source, t.categorie), ('raccord', 'sentier'))
        self.assertTrue(500 < t.longueur_m < 560)
        self.assertEqual(TronconRoute.objects.count(), 6)      # 2 pistes coupées en 2 + liaison nord + traversée
        self.assertLess(r['liaisons'][0]['apres_km'], 1.0)
        self.assertEqual(len(traversees.combler()['traversees']), 0)

    def test_recalcul_de_la_liaison_passe_par_la_traversee(self):
        traversees.combler()
        liaisons_routes.calculer([LiaisonVillage.objects.select_related('village_source', 'village_cible')
                                  .get(pk=self.liaison.pk)], critere='distance')
        self.liaison.refresh_from_db()
        self.assertLess(self.liaison.distance_route_km, 1.0)

    def test_traversee_refusee_jamais_recreee_au_meme_endroit(self):
        traversees.combler()
        refusee = TronconRoute.objects.get(type_voie=traversees.TYPE_VOIE)
        refusee.praticable = False
        refusee.save()
        # Le seul autre passage possible est 1,1 km plus au sud (extrémités des deux pistes).
        r = traversees.combler()
        for t in r['traversees']:
            self.assertGreater(haversine_m(*t['de_xy'], *refusee.geometrie[0]), traversees.RAYON_REFUS_M)
        self.assertEqual(traversees.annuler(), len(r['traversees']))     # la refusée est conservée
        self.assertTrue(TronconRoute.objects.filter(pk=refusee.pk).exists())

    def test_ecart_trop_grand_ignore(self):
        self.assertEqual(len(traversees.combler({'ecart_max_m': 300}, dry_run=True)['traversees']), 0)

    def test_trace_manuel_non_traite(self):
        LiaisonVillage.objects.filter(pk=self.liaison.pk).update(route_manuel=True)
        self.assertEqual(len(traversees.combler(dry_run=True)['traversees']), 0)

    def test_commande_simulation_et_annulation(self):
        call_command('combler_traversees', '--dry-run', '--export-dir', '', stdout=StringIO())
        self.assertEqual(TronconRoute.objects.count(), 3)
        traversees.combler()
        self.assertEqual(traversees.annuler(), 1)
