"""Population desservie par ouvrage / point d'eau.

Source : ``Parcelle.nombre_habitants``. La population d'un ouvrage est la somme
des habitants des parcelles *distinctes* de ses points d'eau (plusieurs points
d'eau sur une meme parcelle ne comptent qu'une fois). ``None`` = aucune donnee
renseignee (different de 0).
"""
from apps.billing.models import PointEau


def population_par_ouvrage(ouvrage_ids):
    """Retourne {str(ouvrage_id): int | None} en une seule requete."""
    ouvrage_ids = [oid for oid in ouvrage_ids if oid]
    resultat = {str(oid): None for oid in ouvrage_ids}
    if not ouvrage_ids:
        return resultat

    lignes = (
        PointEau.objects.filter(ouvrage_id__in=ouvrage_ids, parcelle__isnull=False)
        .values_list('ouvrage_id', 'parcelle_id', 'parcelle__nombre_habitants')
        .distinct()
    )
    vues = set()
    for ouvrage_id, parcelle_id, habitants in lignes:
        cle = (ouvrage_id, parcelle_id)
        if cle in vues or habitants is None:
            continue
        vues.add(cle)
        key = str(ouvrage_id)
        resultat[key] = (resultat.get(key) or 0) + habitants
    return resultat


def population_point_eau(point):
    """Habitants de la parcelle d'un point d'eau (None si inconnu)."""
    parcelle = getattr(point, 'parcelle', None)
    return getattr(parcelle, 'nombre_habitants', None) if parcelle else None
