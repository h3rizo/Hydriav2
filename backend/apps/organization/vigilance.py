"""Accès en lecture aux points de vigilance ouverts d'un ou plusieurs ouvrages.

Un seul point d'entrée pour la liste des ouvrages, l'API mobile (fiche ouvrage, réparations) et
toute autre page : le texte résumé vient toujours d'ici.
"""
import collections
import hashlib

from .models import PointVigilance


def source_conversion_plainte(source_import, source_ligne):
    """Clé stable qui empêche de réimporter une plainte déjà convertie."""
    identifiant = f'{source_import or ""}|{source_ligne or ""}'
    return 'conversion:' + hashlib.sha256(identifiant.encode('utf-8')).hexdigest()[:40]


def _libelle(point):
    cible = (point.cible_libelle or '').strip()
    return f"{cible} : {point.description}" if cible else point.description


def points_ouverts_par_ouvrage(ouvrage_ids):
    """{ouvrage_id: [PointVigilance ouverts, plus récents d'abord]} en une seule requête."""
    resultat = collections.defaultdict(list)
    ids = list(ouvrage_ids)
    if not ids:
        return resultat
    for point in (PointVigilance.objects.filter(ouvrage_id__in=ids, statut='ouvert')
                  .order_by('-date_signalement', '-created_at')):
        resultat[point.ouvrage_id].append(point)
    return resultat


def resume(points, maximum=4):
    """Texte court (infobulle) : une ligne par point, « … et n autre(s) » au-delà du maximum."""
    lignes = [_libelle(p) for p in points[:maximum]]
    reste = len(points) - maximum
    if reste > 0:
        lignes.append(f"… et {reste} autre(s)")
    return '\n'.join(lignes)


def lignes_mobile(points):
    """Lignes pour l'API mobile (affichées telles quelles par l'app : clé -> « clé : valeur »)."""
    return [{
        'cible': (p.cible_libelle or '').strip() or None,
        'description': p.description,
        'date': p.date_signalement.strftime('%d/%m/%Y') if p.date_signalement else None,
        'suite_à_donner': (p.suite_a_donner or '').strip() or None,
    } for p in points]


def textes_mobile(points):
    """Libellés courts (une chaîne par point) pour les écrans de l'app (réparations)."""
    return [_libelle(p) for p in points]
