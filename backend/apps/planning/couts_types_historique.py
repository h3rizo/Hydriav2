"""
Historique des interventions passées, pour aider à remplir un barème de coût type.

Pour une activité, un type de cible (équipement ou point d'eau) et un composant
optionnel, on retrouve les activités déjà réalisées (tables métier avec cible), leurs détails (désignations,
quantités, prix) et on en tire des statistiques par désignation.

Les composants sont une saisie récente : la plupart des interventions passées n'en
ont pas. L'historique est donc « souple » : la sélection s'élargit par niveaux de
précision décroissante tant qu'il n'y a pas assez d'interventions chiffrées.
"""
from collections import defaultdict
from datetime import datetime
from statistics import mean, median

import pytz
from django.db.models import Q

from apps.inspections.models import ComposantTypeEquipement, ComposantTypePointEau
from apps.planning.models import PlanningDetail
from apps.planning.services_activites import TABLES_AVEC_CIBLE
from apps.planning.services_lecture import MODELES, champ

TZ_MADAGASCAR = pytz.timezone('Indian/Antananarivo')
LIMITE_PLANNINGS = 500        # activités analysées au maximum (les plus récentes)
LIMITE_INTERVENTIONS = 15     # interventions détaillées renvoyées à l'écran
SEUIL_AUTO = 3                # interventions chiffrées jugées suffisantes en mode auto

NIVEAU_COMPOSANT = 'composant'    # le composant est renseigné et correspond
NIVEAU_SOUPLE = 'souple'          # composant correspondant OU composant non renseigné
NIVEAU_TYPE = 'type'              # tout le type de cible, quels que soient les composants
NIVEAU_ACTIVITE = 'activite'      # toute l'activité, tous types de cible confondus
NIVEAU_AUTO = 'auto'
NIVEAUX = (NIVEAU_COMPOSANT, NIVEAU_SOUPLE, NIVEAU_TYPE, NIVEAU_ACTIVITE)


def niveaux_a_essayer(composant_id):
    """Niveaux évalués en mode auto, du plus précis au plus large."""
    if composant_id:
        return list(NIVEAUX)
    return [NIVEAU_TYPE, NIVEAU_ACTIVITE]


def choisir_niveau_auto(evaluations, seuil=SEUIL_AUTO):
    """
    evaluations : [(niveau, nb_interventions_chiffrees)] du plus précis au plus large.

    Retient le premier niveau qui atteint le seuil ; sinon celui qui a le plus
    d'interventions chiffrées (à égalité, le plus précis) ; sinon le plus précis.
    """
    for niveau, nb in evaluations:
        if nb >= seuil:
            return niveau
    meilleur = max(evaluations, key=lambda e: e[1])  # max garde le premier en cas d'égalité
    return meilleur[0] if meilleur[1] else evaluations[0][0]


def _tables():
    """Tables d'activités qui portent une cible et des composants (réparations d'abord)."""
    return ['reparations'] + sorted(TABLES_AVEC_CIBLE)


def _activites_du_niveau(table, niveau, fiche_id, genre, type_id, composant_id):
    """QuerySet des activités d'une table pour un niveau de précision."""
    qs = MODELES[table].objects.filter(fiche_poste_id=fiche_id)
    if niveau == NIVEAU_ACTIVITE:
        return qs
    champ_m2m = 'composants_equipement' if genre == 'equipement' else 'composants_point_eau'
    if genre == 'equipement':
        qs = qs.filter(**{f"{champ(table, 'cible_equipement')}__type_equipement_id": type_id})
    else:
        qs = qs.filter(**{f"{champ(table, 'cible_point_eau')}__type_point_eau_id": type_id})
    if niveau == NIVEAU_COMPOSANT:
        qs = qs.filter(**{f'{champ_m2m}__id': composant_id})
    elif niveau == NIVEAU_SOUPLE:
        qs = qs.filter(Q(**{f'{champ_m2m}__id': composant_id}) | Q(**{f'{champ_m2m}__isnull': True}))
    return qs


def _libelle_cible(row):
    if row['eq_id']:
        return row['eq_nom'] or ''
    if row['pe_id']:
        idxls = (row['pe_idxls'] or '').strip()
        return f"{idxls} {row['pe_nomabonne'] or ''}".strip()
    return ''


def interventions_niveau(niveau, fiche_id, genre, type_id, composant_id=None):
    """Interventions d'un niveau de précision donné (les plus récentes d'abord), toutes tables
    métier avec cible confondues. Lecture par values() : ni photos ni objets complets."""
    rows = []
    for table in _tables():
        c_debut, c_eq, c_pe = champ(table, 'date_debut'), champ(table, 'cible_equipement'), champ(table, 'cible_point_eau')
        qs = (_activites_du_niveau(table, niveau, fiche_id, genre, type_id, composant_id)
              .distinct().order_by(f'-{c_debut}')
              .values('id', c_debut, 'ouvrage__nom_ouvrage', f'{c_eq}_id', f'{c_eq}__nom',
                      f'{c_pe}_id', f'{c_pe}__idxls', f'{c_pe}__nomabonne')[:LIMITE_PLANNINGS])
        for r in qs:
            rows.append({
                'id': r['id'], 'table': table, 'date': r[c_debut], 'ouvrage': r['ouvrage__nom_ouvrage'] or '',
                'eq_id': r[f'{c_eq}_id'], 'eq_nom': r[f'{c_eq}__nom'],
                'pe_id': r[f'{c_pe}_id'], 'pe_idxls': r[f'{c_pe}__idxls'], 'pe_nomabonne': r[f'{c_pe}__nomabonne'],
            })
    # comme ORDER BY date DESC de PostgreSQL : dates vides d'abord, puis les plus récentes
    rows.sort(key=lambda r: (r['date'] is None, r['date'] or datetime.min.replace(tzinfo=pytz.utc)), reverse=True)
    rows = rows[:LIMITE_PLANNINGS]
    ids = [r['id'] for r in rows]

    lignes_par_activite = defaultdict(list)
    for detail in (PlanningDetail.objects.filter(activite_id__in=ids)
                   .select_related('designation__type_designation')):
        designation = detail.designation
        lignes_par_activite[detail.activite_id].append({
            'designation_id': str(designation.id),
            'designation': designation.nom,
            'type': designation.type_designation.nom,
            'unite': designation.unite or '',
            'pu_designation': float(designation.prix_unitaire or 0),
            'quantite': float(detail.quantity or 0),
            'pu': float(detail.pu or 0),
            'montant': float(detail.montant or 0),
        })

    # Composants : liaisons m2m des tables métier, noms dans l'ordre du catalogue (comme .all()).
    liaisons = {'composants_equipement': defaultdict(list), 'composants_point_eau': defaultdict(list)}
    par_table = defaultdict(list)
    for r in rows:
        par_table[r['table']].append(r['id'])
    for table, liste in par_table.items():
        qs = MODELES[table].objects.filter(id__in=liste)
        for nom, par_activite in liaisons.items():
            for ident, comp_id in qs.filter(**{f'{nom}__isnull': False}).values_list('id', nom):
                par_activite[ident].append(comp_id)
    composants = defaultdict(list)
    for nom, modele in (('composants_equipement', ComposantTypeEquipement),
                        ('composants_point_eau', ComposantTypePointEau)):
        par_activite = liaisons[nom]
        tous = {c for ids_ in par_activite.values() for c in ids_}
        ordre = list(modele.objects.filter(id__in=tous).values_list('id', 'nom_composant'))
        for ident, ids_ in par_activite.items():
            voulus = set(ids_)
            composants[ident] += [n for cid, n in ordre if cid in voulus]

    interventions = []
    for r in rows:
        lignes = lignes_par_activite.get(r['id'], [])
        interventions.append({
            'planning_id': str(r['id']),
            'date': r['date'].astimezone(TZ_MADAGASCAR).strftime('%d/%m/%Y') if r['date'] else '',
            'ouvrage': r['ouvrage'],
            'cible': _libelle_cible(r),
            'composants': composants.get(r['id'], []),
            'lignes': lignes,
            'total': sum(l['montant'] for l in lignes),
        })
    return interventions


def interventions_historiques(fiche_id, genre, type_id, composant_id=None, niveau=NIVEAU_AUTO):
    """
    Retourne (interventions, niveau_utilise).

    En mode auto, essaie les niveaux du plus précis au plus large (voir choisir_niveau_auto).
    Un niveau demandé explicitement est utilisé tel quel ; « composant » et « souple »
    sans composant choisi retombent sur « type ». Critères obligatoires manquants : ([], niveau).
    """
    if not (fiche_id and genre in ('equipement', 'point_eau')):
        return [], niveau
    if niveau == NIVEAU_ACTIVITE:
        return interventions_niveau(NIVEAU_ACTIVITE, fiche_id, genre, type_id, composant_id), NIVEAU_ACTIVITE
    if not type_id:
        return [], niveau

    if niveau in (NIVEAU_COMPOSANT, NIVEAU_SOUPLE, NIVEAU_TYPE):
        if not composant_id:
            niveau = NIVEAU_TYPE
        return interventions_niveau(niveau, fiche_id, genre, type_id, composant_id), niveau

    # Mode auto
    evaluations, resultats = [], {}
    for candidat in niveaux_a_essayer(composant_id):
        resultats[candidat] = interventions_niveau(candidat, fiche_id, genre, type_id, composant_id)
        nb_chiffrees = sum(1 for i in resultats[candidat] if i['lignes'])
        evaluations.append((candidat, nb_chiffrees))
        if nb_chiffrees >= SEUIL_AUTO:
            break
    retenu = choisir_niveau_auto(evaluations)
    return resultats[retenu], retenu


def agreger_historique(interventions):
    """
    Statistiques à partir de la liste d'interventions.

    Seules les interventions ayant au moins une ligne servent aux statistiques :
    une intervention sans coût saisi fausserait les fréquences. Retourne un dict
    {nb_interventions, nb_sans_detail, total_moyen, total_median, designations}.
    """
    avec_lignes = [i for i in interventions if i['lignes']]
    nb = len(avec_lignes)
    par_designation = defaultdict(list)
    for intervention in avec_lignes:
        # Une désignation saisie plusieurs fois dans la même intervention : on cumule.
        cumul = {}
        for ligne in intervention['lignes']:
            c = cumul.setdefault(ligne['designation_id'], {**ligne, 'quantite': 0.0, 'montant': 0.0})
            c['quantite'] += ligne['quantite']
            c['montant'] += ligne['montant']
        for did, ligne in cumul.items():
            par_designation[did].append(ligne)

    designations = []
    for did, lignes in par_designation.items():
        quantites = [l['quantite'] for l in lignes]
        designations.append({
            'designation_id': did,
            'designation': lignes[0]['designation'],
            'type': lignes[0]['type'],
            'unite': lignes[0]['unite'],
            'pu_designation': lignes[0]['pu_designation'],
            'nb': len(lignes),
            'frequence': round(100 * len(lignes) / nb) if nb else 0,
            'quantite_mediane': round(median(quantites), 2),
            'quantite_moyenne': round(mean(quantites), 2),
            'pu_moyen': round(mean(l['pu'] for l in lignes), 2),
            'montant_moyen': round(mean(l['montant'] for l in lignes), 2),
        })
    designations.sort(key=lambda d: (-d['nb'], -d['montant_moyen'], d['designation']))

    totaux = [i['total'] for i in avec_lignes]
    return {
        'nb_interventions': nb,
        'nb_sans_detail': len(interventions) - nb,
        'total_moyen': round(mean(totaux), 2) if totaux else 0,
        'total_median': round(median(totaux), 2) if totaux else 0,
        'designations': designations,
    }
