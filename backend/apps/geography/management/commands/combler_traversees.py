import csv
import json
import os

from django.core.management.base import BaseCommand

from apps.geography.services import liaisons_routes, traversees


class Command(BaseCommand):
    help = ("Crée les traversées manquantes (rivière, bas-fond) qui font faire de grandes boucles aux itinéraires "
            "suspects de /geography/routes/audit-itineraires/. Toujours lancer d'abord avec --dry-run.")

    def add_arguments(self, parser):
        d = traversees.PARAMETRES_DEFAUT
        parser.add_argument('--dry-run', action='store_true', help="Calcule et exporte sans rien écrire")
        parser.add_argument('--ecart-max-m', type=float, default=d['ecart_max_m'],
                            help="Longueur maximale d'une traversée (défaut %(default)s m)")
        parser.add_argument('--facteur', type=float, default=d['facteur'],
                            help="Pénalité sur la longueur de la traversée (défaut %(default)s)")
        parser.add_argument('--gain-min', type=float, default=d['gain_min'],
                            help="Raccourcissement minimal de la liaison, 0.3 = 30 %% (défaut %(default)s)")
        parser.add_argument('--detour-min-m', type=float, default=d['detour_min_m'],
                            help="Détour minimal par le réseau entre les deux bouts (défaut %(default)s m)")
        parser.add_argument('--passes', type=int, default=5)
        parser.add_argument('--limite', type=int, default=1000, help="Nombre max de liaisons suspectes examinées")
        parser.add_argument('--inclure-introuvables', action='store_true',
                            help="Examine aussi les liaisons « Aucun chemin »")
        parser.add_argument('--export-dir', default='data/traversees',
                            help="Dossier des exports CSV/GeoJSON ('' pour désactiver)")
        parser.add_argument('--recalculer', action='store_true',
                            help="Recalcule ensuite les itinéraires des liaisons (sauf tracés manuels)")
        parser.add_argument('--annuler', action='store_true',
                            help="Supprime les traversées automatiques actives (les refusées sont gardées)")

    def handle(self, *args, **opts):
        if opts['annuler']:
            n = traversees.annuler()
            self.stdout.write(self.style.SUCCESS(f"[OK] {n} traversée(s) supprimée(s). Relancer calculer_liaisons_routieres."))
            return
        params = {'ecart_max_m': opts['ecart_max_m'], 'facteur': opts['facteur'],
                  'gain_min': opts['gain_min'], 'detour_min_m': opts['detour_min_m']}
        r = traversees.combler(params, passes=opts['passes'], dry_run=opts['dry_run'], limite=opts['limite'],
                               inclure_introuvables=opts['inclure_introuvables'], log=self.stdout.write)
        lignes = r['liaisons']
        ameliorees = [l for l in lignes if l['apres_km'] is not None
                      and (l['avant_km'] is None or l['apres_km'] < l['avant_km'] * 0.9)]
        verbe = 'seraient créées' if opts['dry_run'] else 'créées'
        self.stdout.write(self.style.SUCCESS(
            f"[OK] {len(r['traversees'])} traversée(s) {verbe} ; {len(ameliorees)} liaison(s) sur {len(lignes)} "
            f"raccourcies d'au moins 10 %."))
        if opts['export_dir']:
            self._exporter(opts['export_dir'], r)
        if opts['dry_run']:
            return
        if opts['recalculer']:
            qs = liaisons_routes.liaisons_a_recalculer().select_related('village_source', 'village_cible')
            stats = liaisons_routes.calculer(qs)
            self.stdout.write(f"[OK] Recalcul : ok {stats['ok']} | aucun chemin {stats['introuvable']} | "
                              f"hors route {stats['ignore']} | dont à pied direct {stats['direct']}")
        else:
            self.stdout.write("[INFO] Relancer ensuite : calculer_liaisons_routieres (ou --recalculer).")

    def _exporter(self, dossier, r):
        os.makedirs(dossier, exist_ok=True)
        features = []
        with open(os.path.join(dossier, 'traversees.csv'), 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f, delimiter=';')
            w.writerow(['n', 'liaison_declencheuse', 'longueur_m', 'lon_debut', 'lat_debut', 'lon_fin', 'lat_fin',
                        'trajet_avant_m', 'trajet_avec_traversee_m'])
            for n, t in enumerate(r['traversees'], 1):
                (x1, y1), (x2, y2) = t['de_xy'], t['vers_xy']
                w.writerow([n, t['liaison'], round(t['ecart_m']), x1, y1, x2, y2,
                            round(t['actuel_m']) if t['actuel_m'] != float('inf') else '', round(t['cout'])])
                features.append({'type': 'Feature', 'geometry': {'type': 'LineString', 'coordinates': [[x1, y1], [x2, y2]]},
                                 'properties': {'n': n, 'liaison': t['liaison'], 'longueur_m': round(t['ecart_m'])}})
        with open(os.path.join(dossier, 'traversees.geojson'), 'w', encoding='utf-8') as f:
            json.dump({'type': 'FeatureCollection', 'features': features}, f, ensure_ascii=False)
        with open(os.path.join(dossier, 'liaisons.csv'), 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=['liaison_id', 'source', 'cible', 'avant_km', 'apres_km'], delimiter=';')
            w.writeheader()
            w.writerows(r['liaisons'])
        self.stdout.write(f"[INFO] Exports : {os.path.abspath(dossier)}")
