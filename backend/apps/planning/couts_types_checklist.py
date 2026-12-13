"""
Check-list des coûts types à renseigner.

Une ligne = une combinaison (activité, genre de cible, type de cible, composant éventuel).
Les combinaisons « possibles » viennent de trois sources :
  - observées : déjà rencontrées dans les activités passées (tables métier) (base par défaut, ~quelques dizaines) ;
  - barèmes existants : y compris ceux qui ne correspondent à aucune intervention passée ;
  - théoriques (optionnel) : toutes celles que permettent les règles des activités
    (des milliers, la plupart sans objet) : à n'afficher qu'à la demande.

Clé d'une combinaison : (fiche_id, genre, type_id, composant_id | None), en chaînes.
Sans composant = barème de repli valable pour tout le type de cible.
"""
from collections import defaultdict
from statistics import mean

from django.db.models import Count, Sum

from apps.billing.models import TypePointEau
from apps.infrastructure.models import TypeEquipement
from apps.inspections.models import ComposantTypeEquipement, ComposantTypePointEau
from apps.planning.models import PlanningDetail
from apps.planning.repair_classification import (
    classify_repair_family,
    get_reparations_fiches_queryset,
    is_installation_type,
    is_remplacement_type,
)
from apps.planning.reparation_composants import normaliser_nom_composant, regles_fiche
from apps.planning.services_activites import TABLES_AVEC_CIBLE
from apps.planning.services_lecture import MODELES, champ

FAMILLES = {
    'reparation': 'Réparation',
    'rehabilitation': 'Réhabilitation',
    'installation': 'Installation',
    'remplacement': 'Remplacement',
}

STATUT_A_REMPLIR = 'a_remplir'   # aucun barème
STATUT_VIDE = 'vide'             # barème créé mais sans aucune désignation
STATUT_REMPLI = 'rempli'


def famille_fiche(fiche):
    """Famille d'une activité : réparation, réhabilitation, installation ou remplacement."""
    type_name = getattr(getattr(fiche, 'type_activites', None), 'nomtype', '') or ''
    famille = classify_repair_family(type_name=type_name, fiche_label=fiche.tache or '')
    if famille == 'panne':
        return 'reparation'
    if famille:
        return famille
    if is_installation_type(type_name):
        return 'installation'
    if is_remplacement_type(type_name):
        return 'remplacement'
    return ''


def cle_combinaison(fiche_id, genre, type_id, composant_id=None):
    return (str(fiche_id), genre, str(type_id), str(composant_id) if composant_id else None)


def assembler_checklist(observees, bareme_par_cle, theoriques=()):
    """
    Fusionne les trois sources en lignes de check-list (fonction pure).

    observees : {cle: {'nb': int, 'nb_chiffrees': int, 'totaux': [float, ...]}}
    bareme_par_cle : {cle: {'id': str, 'nb_lignes': int}}
    theoriques : itérable de clés.
    """
    lignes = []
    for cle in set(observees) | set(bareme_par_cle) | set(theoriques):
        obs = observees.get(cle) or {'nb': 0, 'nb_chiffrees': 0, 'totaux': []}
        bareme = bareme_par_cle.get(cle)
        if not bareme:
            statut = STATUT_A_REMPLIR
        else:
            statut = STATUT_REMPLI if bareme['nb_lignes'] else STATUT_VIDE
        totaux = obs['totaux']
        lignes.append({
            'cle': cle,
            'cout_type_id': bareme['id'] if bareme else None,
            'statut': statut,
            'observee': cle in observees,
            'nb_historique': obs['nb'],
            'nb_chiffrees': obs['nb_chiffrees'],
            'reel_moyen': round(mean(totaux), 2) if totaux else None,
        })
    return lignes


def tables_avec_cible():
    """Tables d'activités qui portent une cible (équipement / point d'eau) et des composants."""
    return ['reparations'] + sorted(TABLES_AVEC_CIBLE)


def observer_combinaisons(fiche_ids):
    """
    Combinaisons rencontrées dans les activités passées (tables métier), avec leurs effectifs.

    Les composants sont une saisie récente et facultative : chaque activité compte pour sa
    combinaison « sans composant » (tout le type de cible) ET pour chacun de ses composants.
    Coût réel d'une activité = somme SQL de ses PlanningDetail (lien activite_id).
    """
    fiche_ids = list(fiche_ids)
    # Totaux des détails par activité : un seul GROUP BY, via le registre (fiche de l'activité).
    totaux = {
        row['activite_id']: (row['total'], row['nb_details'])
        for row in PlanningDetail.objects.filter(activite__fiche_poste_id__in=fiche_ids)
        .values('activite_id').annotate(total=Sum('montant'), nb_details=Count('id'))
    }
    observees = defaultdict(lambda: {'nb': 0, 'nb_chiffrees': 0, 'totaux': []})
    cles_activite = {}
    for table in tables_avec_cible():
        modele = MODELES[table]
        c_eq, c_pe = champ(table, 'cible_equipement'), champ(table, 'cible_point_eau')
        lignes = modele.objects.filter(fiche_poste_id__in=fiche_ids).values(
            'id', 'fiche_poste_id', f'{c_eq}__type_equipement_id', f'{c_pe}__type_point_eau_id')
        for a in lignes:
            if a[f'{c_eq}__type_equipement_id']:
                genre, type_id = 'equipement', a[f'{c_eq}__type_equipement_id']
            elif a[f'{c_pe}__type_point_eau_id']:
                genre, type_id = 'point_eau', a[f'{c_pe}__type_point_eau_id']
            else:
                continue
            total, nb_details = totaux.get(a['id'], (None, 0))
            p = {'total': total, 'nb_details': nb_details}
            cles_activite[a['id']] = (p, cle_combinaison(a['fiche_poste_id'], genre, type_id))

    def compter(cle, p):
        o = observees[cle]
        o['nb'] += 1
        if p['nb_details'] and (p['total'] or 0) > 0:
            o['nb_chiffrees'] += 1
            o['totaux'].append(float(p['total']))

    for p, cle in cles_activite.values():
        compter(cle, p)

    # Composants (tables m2m des tables métier), seulement pour les activités retenues.
    for table in tables_avec_cible():
        modele = MODELES[table]
        qs = modele.objects.filter(fiche_poste_id__in=fiche_ids)
        liaisons = list(qs.filter(composants_equipement__isnull=False)
                        .values_list('id', 'composants_equipement')) + \
            list(qs.filter(composants_point_eau__isnull=False).values_list('id', 'composants_point_eau'))
        for activite_id, composant_id in liaisons:
            if activite_id not in cles_activite:
                continue
            p, cle = cles_activite[activite_id]
            compter(cle[:3] + (str(composant_id),), p)
    return dict(observees)


def combinaisons_theoriques(fiches):
    """
    Toutes les combinaisons permises par les règles de chaque activité (type de cible admis,
    composants admis, composants facultatifs / obligatoires / sans objet).
    """
    types_eq = list(TypeEquipement.objects.all())
    types_pe = list(TypePointEau.objects.all())
    comp_eq, comp_pe = defaultdict(list), defaultdict(list)
    for c in ComposantTypeEquipement.objects.all():
        comp_eq[c.type_equipement_id].append(c)
    for c in ComposantTypePointEau.objects.all():
        comp_pe[c.type_point_eau_id].append(c)

    cles = set()
    for fiche in fiches:
        regles = regles_fiche(fiche)
        if regles['cible_mode'] == 'non':
            continue
        admis = {normaliser_nom_composant(n) for n in regles['composants_admis']}
        cibles = []
        if regles['cible_types'] in ('equipement', 'les_deux'):
            cibles += [('equipement', t, comp_eq[t.id]) for t in types_eq]
        if regles['cible_types'] in ('point_eau', 'les_deux'):
            cibles += [('point_eau', t, comp_pe[t.id]) for t in types_pe]
        for genre, type_cible, composants in cibles:
            if admis:
                composants = [c for c in composants if normaliser_nom_composant(c.nom_composant) in admis]
            mode = regles['composants_mode']
            if mode != 'obligatoire':
                cles.add(cle_combinaison(fiche.id, genre, type_cible.id))
            if mode != 'non':
                for c in composants:
                    cles.add(cle_combinaison(fiche.id, genre, type_cible.id, c.id))
    return cles


def referentiel():
    """Noms nécessaires à l'affichage : activités (avec famille), types et composants."""
    fiches = {
        str(f.id): {'nom': f.tache, 'famille': famille_fiche(f), 'objet': f}
        for f in get_reparations_fiches_queryset()
    }
    return {
        'fiches': fiches,
        'types': {
            'equipement': {str(t.id): t.nom_type for t in TypeEquipement.objects.all()},
            'point_eau': {str(t.id): t.nom_type for t in TypePointEau.objects.all()},
        },
        'composants': {
            'equipement': {str(c.id): c.nom_composant for c in ComposantTypeEquipement.objects.all()},
            'point_eau': {str(c.id): c.nom_composant for c in ComposantTypePointEau.objects.all()},
        },
    }
