"""Arborescences des affectations pour le bloc de recherche de la Mémoire.

- Thèmes : les mots-clés « Catégorie / Sous-thème » sont regroupés par catégorie.
- Géographie : Région > Commune > Ouvrage, avec le nombre de mails à chaque niveau.
"""
from .classification import THEMES

THEME_SEPARATOR = ' / '
_THEME_ORDER = {name: index for index, (name, _, _) in enumerate(THEMES)}


def build_tag_tree(rows, active_tag='', keep_empty=False):
    """rows : [(nom du mot-clé, nombre de mails)] -> groupes ordonnés comme le tableau des thèmes."""
    groups = {}
    for name, count in rows:
        if not count and not keep_empty:
            continue
        label, sep, leaf = name.partition(THEME_SEPARATOR)
        if not sep:
            label, leaf = name, ''
        group = groups.setdefault(label, {'label': label, 'count': 0, 'leaves': [], 'order': len(_THEME_ORDER) + 1, 'open': False})
        group['count'] += count
        group['order'] = min(group['order'], _THEME_ORDER.get(name, len(_THEME_ORDER) + 1))
        group['leaves'].append({'name': name, 'label': leaf or name, 'count': count, 'active': name == active_tag})
        group['open'] = group['open'] or name == active_tag
    result = sorted(groups.values(), key=lambda g: (g['order'], g['label'].lower()))
    for group in result:
        group['leaves'].sort(key=lambda leaf: (_THEME_ORDER.get(leaf['name'], len(_THEME_ORDER) + 1), leaf['label'].lower()))
        # Un thème sans sous-niveau (ex. « Hydria ») s'affiche comme une simple ligne, sans dossier.
        group['solo'] = len(group['leaves']) == 1 and group['leaves'][0]['name'] == group['label']
    return result


def build_geo_tree(rows, active_region='', active_commune='', active_ouvrage=''):
    """rows : [(region_id, region, commune_id, commune, ouvrage_id, ouvrage, n)] -> Région > Commune > Ouvrage."""
    regions = {}
    for region_id, region, commune_id, commune, ouvrage_id, ouvrage, count in rows:
        r = regions.setdefault(region_id, {'id': region_id, 'name': region or 'Sans région', 'count': 0, 'communes': {}})
        r['count'] += count
        c = r['communes'].setdefault(commune_id, {'id': commune_id, 'name': commune or 'Sans commune', 'count': 0, 'ouvrages': {}})
        c['count'] += count
        if ouvrage_id is not None:
            o = c['ouvrages'].setdefault(ouvrage_id, {'id': ouvrage_id, 'name': ouvrage or '—', 'count': 0})
            o['count'] += count

    def sort_key(node):
        return (node['id'] is None, node['name'].lower())

    result = []
    for r in sorted(regions.values(), key=sort_key):
        r['communes'] = sorted(r['communes'].values(), key=sort_key)
        for c in r['communes']:
            c['ouvrages'] = sorted(c['ouvrages'].values(), key=lambda o: o['name'].lower())
            for o in c['ouvrages']:
                o['active'] = bool(active_ouvrage) and str(o['id']) == active_ouvrage
            c['active'] = bool(active_commune) and str(c['id']) == active_commune
            c['open'] = c['active'] or any(o['active'] for o in c['ouvrages'])
        r['active'] = bool(active_region) and str(r['id']) == active_region
        r['open'] = r['active'] or any(c['open'] for c in r['communes'])
        result.append(r)
    return result
