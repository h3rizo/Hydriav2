"""Options du formulaire « Affecter dans Hydria », partagé par la fiche Mémoire et la Gestion des fichiers.

La géographie est servie en cascade Région > District > Commune > Ouvrage : chaque niveau porte
l'identifiant de son parent, le filtrage se fait côté navigateur (pas d'appel API par sélection).
Le district n'est pas enregistré : il sert seulement à filtrer les communes.
"""


def assignment_options():
    from apps.employees.models import Employe
    from apps.geography.models import Commune, District, Region
    from apps.billing.models import PointEau
    from apps.organization.models import Organisation, Ouvrage

    from django.db.models import Count

    from .models import KnowledgeItem, KnowledgeTag
    from .tree import build_tag_tree

    # Un ouvrage peut desservir plusieurs communes (plusieurs points d'eau) : on garde toutes ses communes.
    ouvrage_communes = {}
    rows = (PointEau.objects.filter(ouvrage__isnull=False, parcelle__village__fokontany__commune__isnull=False)
            .values_list('ouvrage_id', 'parcelle__village__fokontany__commune_id').distinct())
    for ouvrage_id, commune_id in rows:
        ouvrage_communes.setdefault(str(ouvrage_id), set()).add(str(commune_id))

    # Mots-clés existants, regroupés par catégorie : on les choisit dans la liste au lieu de les retaper.
    tag_rows = KnowledgeTag.objects.annotate(n=Count('items')).values_list('name', 'n')
    tag_groups = [{'label': g['label'], 'solo': g['solo'],
                   'leaves': [{'name': leaf['name'], 'label': leaf['label'], 'count': leaf['count']} for leaf in g['leaves']]}
                  for g in build_tag_tree(tag_rows, keep_empty=True)]

    return {
        'tag_groups': tag_groups,
        'regions': [{'id': str(pk), 'name': name}
                    for pk, name in Region.objects.order_by('nom_region').values_list('pk', 'nom_region')],
        'districts': [{'id': str(pk), 'name': name, 'parent': str(region_id or '')}
                      for pk, name, region_id in District.objects.order_by('nom_district')
                      .values_list('pk', 'nom_district', 'region_id')],
        'communes': [{'id': str(pk), 'name': name, 'parent': str(district_id or '')}
                     for pk, name, district_id in Commune.objects.order_by('nom_commune')
                     .values_list('pk', 'nom_commune', 'district_id')],
        'ouvrages': [{'id': str(pk), 'name': name, 'communes': sorted(ouvrage_communes.get(str(pk), ()))}
                     for pk, name in Ouvrage.objects.order_by('nom_ouvrage').values_list('pk', 'nom_ouvrage')],
        'organisations': [{'id': str(pk), 'name': name}
                          for pk, name in Organisation.objects.order_by('nom_organisation')
                          .values_list('pk', 'nom_organisation')],
        'correspondents': [{'id': str(pk), 'name': surnom or nom or ''}
                           for pk, surnom, nom in Employe.objects.order_by('nom')
                           .values_list('pk', 'surnom', 'nom')],
        'workflows': [{'id': value, 'name': label} for value, label in KnowledgeItem.WORKFLOW_CHOICES if value],
    }


def item_assignment_values(item):
    """Valeurs actuelles d'un mail, au format attendu par le formulaire."""
    return {
        'region': str(item.region_id or ''),
        'commune': str(item.commune_id or ''),
        'ouvrage': str(item.ouvrage_id or ''),
        'organisation': str(item.organisation_id or ''),
        'correspondent': str(item.correspondent_id or ''),
        'workflow': item.workflow or '',
        'tags': ', '.join(tag.name for tag in item.tags.all()),
    }
