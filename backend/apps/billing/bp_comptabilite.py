"""
Rapprochement des branchements privés (BP) avec les écritures comptables 748201.

La comptabilité (BaseDiameX, compte 748201) est la source de vérité des
paiements ; l'installation est portée par ``PointEau.datebranchement``.
Aucun pointage manuel : chaque écriture est rattachée à son point d'eau par
l'extraction de sa description (ouvrage + IDXLS).

Les écritures et les installations antérieures à ``ANNEE_MIN`` sont ignorées :
la comptabilité ne couvre pas les paiements d'avant 2025.
"""
import re
import unicodedata
from datetime import date

import pytz
from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
from apps.accounting.models import BaseDiameX

ANNEE_MIN = 2025
COMPTE_INSTALLATION_BP = '748201'
TZ_MADAGASCAR = pytz.timezone('Indian/Antananarivo')

TYPE_DEMANDE = 'demande'
TYPE_INSTALLATION = 'installation'
TYPE_AUTRE = 'autre'


def classer_type_paiement(type_paiement):
    """Traduit le ``type_paiement`` de l'extracteur en demande / installation / autre.

    « Paiement demande installation BP » et « Paiement demande de devis » sont des
    paiements de demande ; « Paiement (pour) (devis) installation BP » est le
    paiement de l'installation, seul à rendre un branchement « payé ».
    """
    texte = (type_paiement or '').lower()
    if not texte:
        return TYPE_AUTRE
    if 'demande' in texte:
        return TYPE_DEMANDE
    return TYPE_INSTALLATION


def _jetons_nom(nom):
    """Ensemble des mots d'un nom, sans accents ni casse (l'ordre est sans importance)."""
    texte = unicodedata.normalize('NFKD', str(nom or '')).encode('ascii', 'ignore').decode('ascii')
    return frozenset(re.findall(r'[a-z0-9]+', texte.lower()))


def rattacher_par_nom(ouvrage, nom_extrait, points_eau):
    """Dernier recours quand l'extraction ne trouve pas le point d'eau par IDXLS.

    ``points_eau`` : liste des points d'eau BP de ``ouvrage`` encore sans écriture
    rattachée. ``nom_extrait`` : nom d'abonné lu dans la description (peut être vide).
    Retourne le PointEau à rattacher, ou ``None`` pour laisser l'écriture dans la
    liste « non rattachées ».
    """
    jetons_extraits = _jetons_nom(nom_extrait)
    if not jetons_extraits:
        return None

    candidats = [(pe, _jetons_nom(pe.nomabonne)) for pe in points_eau]
    # 1) mêmes mots, quel que soit l'ordre (« RAKOTO Jean » = « Jean RAKOTO »)
    exacts = [pe for pe, jetons in candidats if jetons == jetons_extraits]
    if len(exacts) == 1:
        return exacts[0]
    if exacts:
        return None
    # 2) un nom contenu dans l'autre (« RAKOTO » vs « RAKOTO Jean »), si un seul candidat
    inclus = [
        pe for pe, jetons in candidats
        if jetons and (jetons_extraits <= jetons or jetons <= jetons_extraits)
    ]
    return inclus[0] if len(inclus) == 1 else None


def date_locale(valeur):
    """Date calendaire Madagascar d'un DateTimeField (règle timezone du projet)."""
    if not valeur:
        return None
    if valeur.tzinfo is None:
        valeur = TZ_MADAGASCAR.localize(valeur)
    return valeur.astimezone(TZ_MADAGASCAR).date()


def _fmt(d):
    return d.strftime('%d/%m/%Y') if d else None


def _premier_dict(extraction):
    items = extraction if isinstance(extraction, list) else [extraction]
    for item in items:
        if isinstance(item, dict):
            return item
    return {}


def _ecritures_748201(search):
    qs = BaseDiameX.objects.filter(
        compte_code=COMPTE_INSTALLATION_BP,
        date_rec__gte=date(ANNEE_MIN, 1, 1),
    ).exclude(description__isnull=True).exclude(description='')
    if search:
        qs = qs.filter(description__icontains=search)
    return qs.order_by('date_rec', 'id')


def _ligne_ecriture(entry, type_paiement):
    return {
        'id': entry.id,
        'id_access': str(entry.id_access) if entry.id_access is not None else '',
        'prog': (entry.prog or '').strip(),
        'date': _fmt(entry.date_rec),
        'montant': float(entry.montant_in or 0),
        'description': entry.description or '',
        'type': type_paiement,
        'scan': entry.scan or '',
    }


def rapprocher(points_eau_qs, ouvrage_ids_autorises=None, search=''):
    """Construit les listes payés/installés à partir de la comptabilité.

    ``points_eau_qs`` : points d'eau BP déjà filtrés (permissions, ouvrage, recherche).
    ``ouvrage_ids_autorises`` : ``None`` = aucune restriction (superuser), sinon
    ensemble d'identifiants d'ouvrage visibles ; les écritures sans ouvrage reconnu
    ne sont alors pas montrées.
    """
    pe_par_id = {
        pe.id: pe
        for pe in points_eau_qs.select_related(
            'ouvrage', 'parcelle__village__fokontany__commune'
        )
    }
    autorises = None if ouvrage_ids_autorises is None else set(ouvrage_ids_autorises)

    ecritures_par_pe = {pe_id: [] for pe_id in pe_par_id}
    non_rattachees = []
    ignorees_avant_annee = 0
    hors_perimetre = 0
    installations_ignorees = set()

    for pe in pe_par_id.values():
        d = date_locale(pe.datebranchement)
        if d and d.year < ANNEE_MIN:
            installations_ignorees.add(pe.id)

    for entry in _ecritures_748201(search):
        extraction = _premier_dict(
            extraire_ouvrage_et_mois_generique(entry.description, COMPTE_INSTALLATION_BP)
        )
        type_paiement = classer_type_paiement(extraction.get('type_paiement'))
        ouvrage = extraction.get('ouvrage_obj')
        pe = extraction.get('point_eau_obj')

        if ouvrage and autorises is not None and ouvrage.id not in autorises:
            hors_perimetre += 1
            continue

        if pe is None and ouvrage is not None:
            candidats = [
                p for p in pe_par_id.values()
                if p.ouvrage_id == ouvrage.id and not ecritures_par_pe[p.id]
            ]
            pe = rattacher_par_nom(ouvrage, extraction.get('point_eau_nom_extrait'), candidats)

        ligne = _ligne_ecriture(entry, type_paiement)

        if pe is None:
            if autorises is not None and ouvrage is None:
                hors_perimetre += 1
                continue
            if ouvrage is None:
                motif = "Ouvrage non reconnu"
            elif extraction.get('point_eau_match_count', 0) > 1:
                motif = "IDXLS présent plusieurs fois dans l'ouvrage"
            elif not extraction.get('point_eau_idxls'):
                motif = "IDXLS absent de la description"
            else:
                motif = "Aucun point d'eau avec cet IDXLS dans l'ouvrage"
            ligne.update({
                'motif': motif,
                'ouvrage': ouvrage.nom_ouvrage if ouvrage else (extraction.get('ouvrage_nom') or '-'),
                'nom_extrait': extraction.get('point_eau_nom_extrait') or '',
            })
            non_rattachees.append(ligne)
            continue

        if pe.id in installations_ignorees:
            ignorees_avant_annee += 1
            continue
        if pe.id not in pe_par_id:
            hors_perimetre += 1
            continue
        ecritures_par_pe[pe.id].append(ligne)

    groupes = {
        'paye_installe': [],
        'installe_non_paye': [],
        'paye_non_installe': [],
        'demande_seule': [],
    }

    for pe_id, pe in pe_par_id.items():
        if pe_id in installations_ignorees:
            continue
        lignes = ecritures_par_pe[pe_id]
        installations = [l for l in lignes if l['type'] == TYPE_INSTALLATION]
        demandes = [l for l in lignes if l['type'] == TYPE_DEMANDE]
        installe = pe.datebranchement is not None
        paye = bool(installations)

        if not installe and not lignes:
            continue

        commune = None
        village = pe.parcelle.village if pe.parcelle and pe.parcelle.village else None
        if village and village.fokontany and village.fokontany.commune:
            commune = village.fokontany.commune.nom_commune

        ligne_pe = {
            'id': str(pe.id),
            'code': pe.code_point_eau or '-',
            'idxls': pe.idxls or '-',
            'nom_abonne': pe.nomabonne or '-',
            'telephone': pe.numeroteleph or '-',
            'village': village.nom_village if village else '-',
            'commune': commune or 'Sans commune',
            'ouvrage': pe.ouvrage.nom_ouvrage if pe.ouvrage else '-',
            'date_branchement': _fmt(date_locale(pe.datebranchement)),
            'montant_demande': sum(l['montant'] for l in demandes),
            'date_demande': demandes[-1]['date'] if demandes else None,
            'montant_installation': sum(l['montant'] for l in installations),
            'date_installation': installations[-1]['date'] if installations else None,
            'ecritures': lignes,
        }

        if paye and installe:
            groupes['paye_installe'].append(ligne_pe)
        elif installe:
            groupes['installe_non_paye'].append(ligne_pe)
        elif paye:
            groupes['paye_non_installe'].append(ligne_pe)
        else:
            groupes['demande_seule'].append(ligne_pe)

    for liste in groupes.values():
        liste.sort(key=lambda r: (r['ouvrage'], r['nom_abonne']))

    stats = {nom: len(liste) for nom, liste in groupes.items()}
    stats['non_rattachees'] = len(non_rattachees)
    stats['installations_avant_annee_ignorees'] = len(installations_ignorees)
    stats['ecritures_avant_annee_ignorees'] = ignorees_avant_annee
    stats['hors_perimetre'] = hors_perimetre
    stats['montant_installation_total'] = sum(
        r['montant_installation'] for r in groupes['paye_installe'] + groupes['paye_non_installe']
    )

    return {
        'groupes': groupes,
        'non_rattachees': non_rattachees,
        'stats': stats,
        'annee_min': ANNEE_MIN,
    }
