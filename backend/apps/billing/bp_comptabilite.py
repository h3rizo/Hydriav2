"""
Rapprochement des branchements privés (BP) avec les écritures comptables 748201.

La comptabilité (BaseDiameX, compte 748201) est la source de vérité des
paiements ; l'installation est portée par ``PointEau.datebranchement``.
Aucun pointage manuel : chaque écriture est rattachée à son point d'eau par
l'extraction de sa description (ouvrage + IDXLS).

Depuis ``ANNEE_MIN`` les paiements viennent de BaseDiameX ; avant, de la compta
historique (EcritureHistorique, lecture seule, rattachée par ouvrage + IDXLS). Les
installations antérieures à ``COMPTA_DEBUT`` (juillet 2019) sont ignorées : aucune
comptabilité ne les couvre.
"""
import re
import unicodedata
from datetime import date
from decimal import Decimal

import pytz
from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
from apps.accounting.models import BaseDiameX

ANNEE_MIN = 2025  # BaseDiameX (DiameX) couvre à partir de cette année
# Avant, la compta historique (EcritureHistorique, partie double) couvre depuis juillet 2019.
COMPTA_DEBUT = date(2019, 7, 1)
COMPTE_INSTALLATION_BP = '748201'
ABONNE_PAGE = 'prive'  # seul type d'abonné suivi sur la page
TZ_MADAGASCAR = pytz.timezone('Indian/Antananarivo')

TYPE_DEMANDE = 'demande'
TYPE_INSTALLATION = 'installation'
TYPE_AUTRE = 'autre'


def q_points_eau_bp():
    """Points d'eau de type « Branchement » ; le type d'abonné « Privé » est appliqué par ``rapprocher``.

    Un branchement privé = le couple type de point d'eau « Branchement » + type d'abonné « Privé ».
    Les autres abonnés d'un Branchement (Institutionnel, Public...) restent candidats au rattachement
    par nom pour que leurs écritures soient écartées sans bruit, et comptés dans les exclus.
    """
    from django.db.models import Q

    return Q(type_point_eau__nom_type__iregex=r'^\s*Branchement\s*$')


SEUIL_INSTALLATION_HISTORIQUE = Decimal('100000')


def classer_type_paiement_historique(ecriture):
    """Type d'une écriture de la compta historique (avant 2025).

    Les libellés d'avant 2025 n'ont pas de format uniforme : le montant décide.
    Plus de 100 000 Ar = paiement d'installation BP ; en dessous = paiement de demande
    (droit sur demande, acompte...). Net = crédit - débit.
    """
    net = ecriture.credit - ecriture.debit
    return TYPE_INSTALLATION if net > SEUIL_INSTALLATION_HISTORIQUE else TYPE_DEMANDE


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
    """Rapproche le nom d'abonné du libellé d'un abonné du même ouvrage (sans IDXLS).

    ``points_eau`` : tous les points d'eau BP de ``ouvrage`` (un abonné qui paie
    plusieurs fois reste rattachable). ``nom_extrait`` : nom lu dans la description.
    Retourne le PointEau à rattacher, ou ``None`` si le nom est absent, inconnu ou
    ambigu : l'écriture reste alors dans « non rattachées ».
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
    # 2) un nom contenu dans l'autre (« RAKOTO Jean » vs « RAKOTO Jean Pierre »), si un
    #    seul candidat ; le plus court doit avoir au moins 2 mots (un prénom seul est trop vague)
    inclus = [
        pe for pe, jetons in candidats
        if jetons and (
            (jetons_extraits <= jetons and len(jetons_extraits) >= 2)
            or (jetons <= jetons_extraits and len(jetons) >= 2)
        )
    ]
    return inclus[0] if len(inclus) == 1 else None


def date_locale(valeur):
    """Date calendaire Madagascar d'un DateTimeField (règle timezone du projet)."""
    if not valeur:
        return None
    if valeur.tzinfo is None:
        valeur = TZ_MADAGASCAR.localize(valeur)
    return valeur.astimezone(TZ_MADAGASCAR).date()


def _nom_utilisable(nom):
    """Nom d'abonné lu dans le libellé, ou '' si c'est en fait le type de paiement.

    L'extracteur général prend le 1er segment du libellé même quand il n'y a pas de nom
    (« Paiement pour installation BP_81_Vohipeno »).
    """
    nom = (nom or '').strip()
    ascii_nom = unicodedata.normalize('NFKD', nom).encode('ascii', 'ignore').decode('ascii')
    if re.search(r'paiem?ent|installation|devis|demande', ascii_nom, re.IGNORECASE):
        return ''
    return nom


def _resoudre_point_eau(extraction, candidats_par_ouvrage):
    """(point d'eau, rattaché_par_nom) : IDXLS d'abord, sinon nom d'abonné dans l'ouvrage.

    On ne fait confiance au point d'eau de l'extracteur que s'il vient d'un couple
    ouvrage + IDXLS unique : son repli par nom prend le premier homonyme venu, même
    d'un autre ouvrage. Le rapprochement par nom est refait ici, avec règle d'unicité.
    """
    pe = extraction.get('point_eau_obj')
    ouvrage = extraction.get('ouvrage_obj')
    if (
        pe is not None
        and extraction.get('point_eau_match_count') == 1
        and (ouvrage is None or pe.ouvrage_id == ouvrage.id)
    ):
        return pe, False
    if ouvrage is None:
        return None, False
    pe = rattacher_par_nom(
        ouvrage,
        _nom_utilisable(extraction.get('point_eau_nom_extrait')),
        candidats_par_ouvrage.get(ouvrage.id, []),
    )
    return pe, pe is not None


def _candidats_par_ouvrage(points_eau):
    par_ouvrage = {}
    for pe in points_eau:
        par_ouvrage.setdefault(pe.ouvrage_id, []).append(pe)
    return par_ouvrage


def apercu_extraction(description, points_eau_bp=None):
    """Ce que l'extraction comprend d'un libellé 748201 (aperçu avant enregistrement).

    ``points_eau_bp`` : points d'eau BP où chercher par nom quand l'IDXLS ne suffit pas.
    """
    extraction = _premier_dict(extraire_ouvrage_et_mois_generique(description or '', COMPTE_INSTALLATION_BP))
    ouvrage = extraction.get('ouvrage_obj')
    candidats = _candidats_par_ouvrage(
        [p for p in (points_eau_bp or []) if ouvrage and p.ouvrage_id == ouvrage.id]
    )
    pe, par_nom = _resoudre_point_eau(extraction, candidats)
    return {
        'ouvrage': ouvrage.nom_ouvrage if ouvrage else None,
        'ouvrage_id': str(ouvrage.id) if ouvrage else None,
        'ouvrage_nom_lu': extraction.get('ouvrage_nom'),
        'idxls': extraction.get('point_eau_idxls'),
        'nom_extrait': _nom_utilisable(extraction.get('point_eau_nom_extrait')),
        'type': classer_type_paiement(extraction.get('type_paiement')),
        'point_eau': pe.nomabonne if pe else None,
        'nb_points_eau': extraction.get('point_eau_match_count', 0),
        'rattache': pe is not None,
        'par_nom': par_nom,
        'hors_page': pe is not None and pe.typeabonne != ABONNE_PAGE,
    }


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


def _ligne_ecriture(entry, type_paiement, par_nom=False):
    return {
        'par_nom': par_nom,
        'id': entry.id,
        'id_access': str(entry.id_access) if entry.id_access is not None else '',
        'prog': (entry.prog or '').strip(),
        'date': _fmt(entry.date_rec),
        'montant': float(entry.montant_in or 0),
        'description': entry.description or '',
        'type': type_paiement,
        'scan': entry.scan or '',
    }


def _ligne_historique(ecriture, type_paiement):
    """Même forme que ``_ligne_ecriture`` pour une écriture de la compta historique."""
    return {
        'par_nom': False,
        'id': None,
        'historique': True,
        'historique_id': str(ecriture.id),
        'numero_ouvrage': ecriture.ancien_numero_ouvrage,
        'numero_pdo': ecriture.ancien_numero_pdo,
        'modifie': bool(ecriture.modifie_le),
        'id_access': '',
        'prog': '',
        'date': _fmt(ecriture.date_ecriture),
        'montant': float(ecriture.credit - ecriture.debit),
        'description': ecriture.libelle or '',
        'type': type_paiement,
        'scan': '',
    }


def rapprocher(points_eau_qs, ouvrage_ids_autorises=None, search='', candidats_qs=None, ouvrage_id=None):
    """Construit les listes payés/installés à partir de la comptabilité.

    ``points_eau_qs`` : points d'eau BP déjà filtrés (permissions, ouvrage, recherche).
    ``ouvrage_ids_autorises`` : ``None`` = aucune restriction (superuser), sinon
    ensemble d'identifiants d'ouvrage visibles ; les écritures sans ouvrage reconnu
    ne sont alors pas montrées.
    ``candidats_qs`` : tous les BP visibles (sans filtre de recherche) pour le rattachement
    par nom ; par défaut ``points_eau_qs``.
    ``ouvrage_id`` : ne garde que cet ouvrage ; la liste ``ouvrages`` du résultat reste celle
    de toute la page.
    """
    tous_les_bp = list(points_eau_qs.select_related(
        'ouvrage', 'parcelle__village__fokontany__commune'
    ))
    # Seuls les abonnés Privé sont gérés ici ; les autres (Institutionnel, Public...) restent
    # candidats au rattachement par nom pour que leurs écritures soient écartées sans bruit.
    pe_par_id = {pe.id: pe for pe in tous_les_bp if pe.typeabonne == ABONNE_PAGE}
    exclus_type_abonne = len(tous_les_bp) - len(pe_par_id)
    candidats_par_ouvrage = _candidats_par_ouvrage(
        list(candidats_qs) if candidats_qs is not None else tous_les_bp
    )
    autorises = None if ouvrage_ids_autorises is None else {str(x) for x in ouvrage_ids_autorises}

    ecritures_par_pe = {pe_id: [] for pe_id in pe_par_id}
    non_rattachees = []
    ignorees_avant_annee = 0
    hors_perimetre = 0
    installations_ignorees = set()

    for pe in pe_par_id.values():
        d = date_locale(pe.datebranchement)
        if d and d < COMPTA_DEBUT:
            installations_ignorees.add(pe.id)

    for entry in _ecritures_748201(search):
        extraction = _premier_dict(
            extraire_ouvrage_et_mois_generique(entry.description, COMPTE_INSTALLATION_BP)
        )
        type_paiement = classer_type_paiement(extraction.get('type_paiement'))
        ouvrage = extraction.get('ouvrage_obj')

        if ouvrage and autorises is not None and str(ouvrage.id) not in autorises:
            hors_perimetre += 1
            continue

        pe, par_nom = _resoudre_point_eau(extraction, candidats_par_ouvrage)
        ligne = _ligne_ecriture(entry, type_paiement, par_nom)

        if pe is None:
            if autorises is not None and ouvrage is None:
                hors_perimetre += 1
                continue
            if ouvrage is None:
                motif = "Ouvrage non reconnu"
            elif _nom_utilisable(extraction.get('point_eau_nom_extrait')):
                motif = "Nom d'abonné introuvable ou ambigu dans l'ouvrage"
                if extraction.get('point_eau_idxls'):
                    motif += " (et IDXLS sans correspondance unique)"
            elif extraction.get('point_eau_match_count', 0) > 1:
                motif = "IDXLS présent plusieurs fois dans l'ouvrage"
            elif extraction.get('point_eau_idxls'):
                motif = "Aucun point d'eau avec cet IDXLS dans l'ouvrage"
            else:
                motif = "Ni IDXLS ni nom d'abonné dans le libellé"
            # Mêmes conditions que la vue accounting.ordre_travail_branchement (page 748201 de la compta) :
            # paiement d'installation, montant hors 5000, ouvrage + IDXLS + nom lus, point d'eau absent.
            ot_eligible = bool(
                type_paiement == TYPE_INSTALLATION
                and extraction.get('type_paiement') == 'Paiement installation BP'
                and float(entry.montant_in or 0) != 5000
                and ouvrage
                and extraction.get('point_eau_idxls')
                and extraction.get('point_eau_nom_extrait')
                and extraction.get('point_eau_match_count', 0) <= 1
                and not extraction.get('point_eau_obj')
            )
            ligne.update({
                'ot_eligible': ot_eligible,
                'motif': motif,
                'ouvrage': ouvrage.nom_ouvrage if ouvrage else (extraction.get('ouvrage_nom') or '-'),
                'ouvrage_id': str(ouvrage.id) if ouvrage else None,
                'nom_extrait': _nom_utilisable(extraction.get('point_eau_nom_extrait')),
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

    # Compta historique (avant 2025) : rattachement par ouvrage + IDXLS (= « N° pdo » de l'archive).
    from apps.accounting.historique_lecture import ecritures_bp as ecritures_bp_historiques
    for ecriture in ecritures_bp_historiques(search):
        ouv_hist_id = ecriture.ouvrage_id
        if ouv_hist_id and autorises is not None and str(ouv_hist_id) not in autorises:
            hors_perimetre += 1
            continue
        type_paiement = classer_type_paiement_historique(ecriture)
        ligne = _ligne_historique(ecriture, type_paiement)
        idxls = ecriture.ancien_numero_pdo
        trouves = [
            p for p in candidats_par_ouvrage.get(ouv_hist_id, [])
            if idxls is not None and str(p.idxls or '').strip() == str(idxls)
        ]
        if len(trouves) != 1:
            if autorises is not None and ouv_hist_id is None:
                hors_perimetre += 1
                continue
            ligne.update({
                'ot_eligible': False,
                'motif': "Historique : " + (
                    "ouvrage non reconnu" if not ouv_hist_id
                    else "point d'eau introuvable ou ambigu pour cet IDXLS"
                ),
                'ouvrage': ecriture.ouvrage.nom_ouvrage if ecriture.ouvrage else (ecriture.client or '-'),
                'ouvrage_id': str(ouv_hist_id) if ouv_hist_id else None,
                'nom_extrait': '',
            })
            non_rattachees.append(ligne)
            continue
        pe = trouves[0]
        if pe.id in installations_ignorees:
            ignorees_avant_annee += 1
            continue
        if pe.id not in pe_par_id:
            hors_perimetre += 1
            continue
        ecritures_par_pe[pe.id].append(ligne)

    from .models_bp_explication import ExplicationBPNonPaye
    explications = {
        e.point_eau_id: e
        for e in ExplicationBPNonPaye.objects.filter(point_eau_id__in=list(pe_par_id))
    }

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
            'ouvrage_id': str(pe.ouvrage_id) if pe.ouvrage_id else None,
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
            expl = explications.get(pe_id)
            ligne_pe['explication'] = {
                'motif': expl.motif,
                'motif_libelle': expl.get_motif_display(),
                'commentaire': expl.commentaire,
            } if expl else None
            groupes['installe_non_paye'].append(ligne_pe)
        elif paye:
            groupes['paye_non_installe'].append(ligne_pe)
        else:
            groupes['demande_seule'].append(ligne_pe)

    for liste in groupes.values():
        liste.sort(key=lambda r: (r['ouvrage'], r['nom_abonne']))

    # Liste du filtre « Ouvrage » : uniquement les ouvrages présents dans la page, calculée
    # avant d'appliquer le filtre pour qu'elle reste stable une fois un ouvrage choisi.
    ouvrages = {}
    for ligne_page in [r for liste in groupes.values() for r in liste] + non_rattachees:
        if ligne_page.get('ouvrage_id'):
            ouvrages[ligne_page['ouvrage_id']] = ligne_page['ouvrage']
    ouvrages = [{'id': k, 'nom': v} for k, v in sorted(ouvrages.items(), key=lambda kv: kv[1].lower())]

    if ouvrage_id and str(ouvrage_id) != 'all':
        voulu = str(ouvrage_id)
        groupes = {nom: [r for r in liste if r.get('ouvrage_id') == voulu] for nom, liste in groupes.items()}
        non_rattachees = [r for r in non_rattachees if r.get('ouvrage_id') == voulu]

    stats = {nom: len(liste) for nom, liste in groupes.items()}
    stats['non_rattachees'] = len(non_rattachees)
    stats['installe_non_paye_expliques'] = sum(1 for r in groupes['installe_non_paye'] if r.get('explication'))
    stats['installe_non_paye_a_regulariser'] = stats['installe_non_paye'] - stats['installe_non_paye_expliques']
    stats['non_rattachees_installation'] = sum(1 for r in non_rattachees if r.get('type') == TYPE_INSTALLATION)
    stats['non_rattachees_demande'] = sum(1 for r in non_rattachees if r.get('type') == TYPE_DEMANDE)
    stats['installations_avant_annee_ignorees'] = len(installations_ignorees)
    stats['ecritures_avant_annee_ignorees'] = ignorees_avant_annee
    stats['hors_perimetre'] = hors_perimetre
    stats['exclus_type_abonne'] = exclus_type_abonne
    stats['montant_installation_total'] = sum(
        r['montant_installation'] for r in groupes['paye_installe'] + groupes['paye_non_installe']
    )

    return {
        'groupes': groupes,
        'non_rattachees': non_rattachees,
        'ouvrages': ouvrages,
        'stats': stats,
        'annee_min': COMPTA_DEBUT.strftime('%m/%Y'),
    }
