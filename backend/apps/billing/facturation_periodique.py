"""Facturation périodique à l'avance : identification des candidats, calcul des factures, règles de calendrier.

Voir `models_facturation_periodique.py` pour le principe. Ce module ne dépend pas de l'interface : les fonctions
`evaluer_stabilite` et `calculer_montant_periodique` sont testables seules.
"""
import math
import statistics
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

# Valeurs par défaut de l'identification (modifiables dans la page Analyse de consommation)
SEUIL_MOYENNE_M3_DEFAUT = 6.0      # m³ par mois : en dessous, consommation « faible »
CV_MAX_DEFAUT = 0.35               # écart-type / moyenne : au-dessus, consommation irrégulière
MIN_MOIS_DEFAUT = 9                # mois de données minimum dans l'année analysée

LIBELLES_PERIODICITE = {'annuelle': 'Annuelle', 'semestrielle': 'Semestrielle', 'trimestrielle': 'Trimestrielle'}


def evaluer_stabilite(volumes_mensuels, seuil_moyenne=SEUIL_MOYENNE_M3_DEFAUT, cv_max=CV_MAX_DEFAUT,
                      min_mois=MIN_MOIS_DEFAUT):
    """Mesures de faible consommation / stabilité d'un branchement à partir de ses volumes mensuels (m³).

    Seuls les mois avec volume > 0 comptent. Retourne un dict avec `moyenne`, `ecart_type`, `cv`, `nb_mois`,
    `faible`, `stable`, `eligible` ; None s'il n'y a aucune donnée exploitable.
    """
    valeurs = [float(v) for v in volumes_mensuels if v and float(v) > 0]
    if not valeurs:
        return None
    moyenne = statistics.fmean(valeurs)
    ecart_type = statistics.pstdev(valeurs) if len(valeurs) > 1 else 0.0
    cv = ecart_type / moyenne if moyenne > 0 else 0.0
    nb_mois = len(valeurs)
    faible = moyenne <= seuil_moyenne
    stable = cv <= cv_max
    return {
        'moyenne': round(moyenne, 3),
        'ecart_type': round(ecart_type, 3),
        'cv': round(cv, 3),
        'nb_mois': nb_mois,
        'faible': faible,
        'stable': stable,
        'eligible': faible and stable and nb_mois >= min_mois,
    }


def contrat_actif(point_eau_id, a_date=None):
    """Contrat de facturation périodique actif d'un point d'eau (None si facturation mensuelle)."""
    from django.db.models import Q
    from .models import ContratFacturationPeriodique
    qs = ContratFacturationPeriodique.objects.filter(point_eau_id=point_eau_id, statut='actif')
    if a_date is not None:
        qs = qs.filter(Q(date_fin__isnull=True) | Q(date_fin__gte=a_date))
    return qs.order_by('-created_at').first()


def contrats_actifs_par_point(point_eau_ids):
    """{point_eau_id (str): contrat} pour une liste de points d'eau (une requête)."""
    from .models import ContratFacturationPeriodique
    resultat = {}
    for c in ContratFacturationPeriodique.objects.filter(
        point_eau_id__in=list(point_eau_ids), statut='actif', date_fin__isnull=True,
    ).order_by('created_at'):
        resultat[str(c.point_eau_id)] = c
    return resultat


def est_mois_cloture(contrat, mois_releve):
    return mois_releve in contrat.mois_releve_cloture()


def _d(valeur):
    return Decimal(str(valeur or 0))


def _mois_ecart(d1, d2):
    return (d2.year * 12 + d2.month) - (d1.year * 12 + d1.month)


def montant_pour_volume_mensuel(point_eau, volume_mensuel, date_ref, calcul_mensuel):
    """Montant d'UN mois pour un volume mensuel donné (abonnement + tranches, arrondi 100 Ar), via le calcul
    des factures mensuelles. `calcul_mensuel(releve, volume_carte_sociale=...)` = calcul mensuel existant."""
    from .models import Releve
    temporaire = Releve(
        point_eau=point_eau, datereleve=date_ref,
        consommation=float(volume_mensuel), volume_non_facture=0, volume_carte_sociale=0,
    )
    return calcul_mensuel(temporaire, volume_carte_sociale=0)


def volume_periode_ecoulee(releve, contrat):
    """Volume facturable (m³) consommé depuis la dernière facture réelle, et nombre de mois écoulés.

    Retourne (volume, mois_ecoules, precedent_facture). Les relevés intermédiaires (non facturés, montant 0 ou
    vide) de la période sont additionnés avec le relevé de clôture.
    """
    from .models import Releve
    precedent = Releve.objects.filter(
        point_eau_id=releve.point_eau_id, datereleve__lt=releve.datereleve, montant__gt=0,
    ).order_by('-datereleve').first()
    if precedent:
        borne = precedent.datereleve
    elif contrat.date_debut:
        borne = contrat.date_debut - timedelta(days=1)
    else:
        borne = None

    qs = Releve.objects.filter(point_eau_id=releve.point_eau_id, datereleve__lte=releve.datereleve)
    if borne:
        qs = qs.filter(datereleve__gt=borne)
    if getattr(releve, 'pk', None):
        qs = qs.exclude(pk=releve.pk)
    volume = 0.0
    for r in qs.only('volume_facture', 'consommation'):
        volume += float(r.volume_facture if r.volume_facture is not None else (r.consommation or 0))
    propre = releve.volume_facture if releve.volume_facture is not None else (releve.consommation or 0)
    volume += max(0.0, float(propre))

    if precedent:
        mois = _mois_ecart(precedent.datereleve, releve.datereleve)
    elif contrat.date_debut:
        mois = _mois_ecart(contrat.date_debut, releve.datereleve) + 1
    else:
        mois = contrat.nb_mois
    return max(0.0, volume), max(1, mois), precedent


def calculer_montant_periodique(releve, contrat, calcul_mensuel):
    """Facture périodique d'un relevé de CLÔTURE : ajustement de la période écoulée + avance de la suivante.

    `calcul_mensuel` : le calcul de facture mensuelle (`_calculer_montant_mensuel_releve`).
    Format de retour identique à celui du calcul mensuel, plus la clé `periodique`.
    """
    point_eau = releve.point_eau
    nb_mois_suivant = contrat.nb_mois

    volume_reel, mois_ecoules, precedent = volume_periode_ecoulee(releve, contrat)
    moyenne_reelle = volume_reel / mois_ecoules

    # 1. Réel de la période écoulée, facturé comme le serait la facture mensuelle de chaque mois
    reel = montant_pour_volume_mensuel(point_eau, moyenne_reelle, releve.datereleve, calcul_mensuel)
    if not reel['success']:
        return reel
    cout_reel = _d(reel['montant_total']) * mois_ecoules

    # 2. Avance déjà versée pour cette période (facture périodique précédente), sinon rien
    avance_deja_facturee = Decimal('0')
    if precedent is not None and precedent.periodicite_facturation and precedent.montant_periode_suivante:
        avance_deja_facturee = _d(precedent.montant_periode_suivante)
    ajustement = cout_reel - avance_deja_facturee

    # 3. Prévision de la période à venir : réel moyen si une période complète vient de s'écouler, sinon prévision
    #    saisie sur le contrat (à défaut, réel moyen)
    if mois_ecoules >= nb_mois_suivant and moyenne_reelle > 0:
        volume_prevu_mensuel = moyenne_reelle
        source_prevision = 'reel'
    elif _d(contrat.volume_prevu_mensuel) > 0:
        volume_prevu_mensuel = float(contrat.volume_prevu_mensuel)
        source_prevision = 'contrat'
    else:
        volume_prevu_mensuel = moyenne_reelle
        source_prevision = 'reel'
    avance = montant_pour_volume_mensuel(point_eau, volume_prevu_mensuel, releve.datereleve, calcul_mensuel)
    if not avance['success']:
        return avance
    avance_suivante = _d(avance['montant_total']) * nb_mois_suivant

    brut = ajustement + avance_suivante
    total = max(Decimal('0'), brut)
    # La facture ne peut pas être négative : si l'avoir (avance précédente trop élevée) dépasse la nouvelle
    # avance, le surplus n'est pas perdu, il reste acquis à l'abonné pour la période à venir.
    surplus_reporte = max(Decimal('0'), -brut)
    avance_acquise = avance_suivante + surplus_reporte
    detail = dict(avance['detail'])
    detail.update({
        'abonnement': float(_d(avance['detail'].get('abonnement')) * nb_mois_suivant),
        'volume_consomme': round(volume_reel, 3),
        'volume_carte_sociale': 0.0,
        'volume_non_facture': 0.0,
        'volume_facture': round(volume_reel, 3),
        'volume_calcule': round(volume_prevu_mensuel * nb_mois_suivant, 3),
        'tranches': [],
        'montant_volume': float(avance_suivante),
        'montant_ht': float(total),
        'taxe_communale': float(total * Decimal('0.07')),
        'montant_arrondi': float(total),
        'montant_ttc': float(total),
    })
    return {
        'success': True,
        'montant_total': float(total),
        'tarif_abonne_label': avance.get('tarif_abonne_label', ''),
        'detail': detail,
        'periodique': {
            'facturable': True,
            'periodicite': contrat.periodicite,
            'periodicite_label': LIBELLES_PERIODICITE.get(contrat.periodicite, contrat.periodicite),
            'mois_ecoules': mois_ecoules,
            'volume_reel_periode': round(volume_reel, 3),
            'moyenne_reelle_mensuelle': round(moyenne_reelle, 3),
            'cout_reel_periode': float(cout_reel),
            'avance_deja_facturee': float(avance_deja_facturee),
            'ajustement': float(ajustement),
            'nb_mois_periode_suivante': nb_mois_suivant,
            'volume_prevu_mensuel': round(volume_prevu_mensuel, 3),
            'volume_prevu_periode': round(volume_prevu_mensuel * nb_mois_suivant, 3),
            'source_prevision': source_prevision,
            'avance_periode_suivante': float(avance_suivante),
            'avoir_reporte': float(surplus_reporte),
            'avance_acquise_periode_suivante': float(avance_acquise),
        },
    }


def resultat_non_facturable(releve, contrat):
    """Relevé intermédiaire d'un branchement en facturation périodique : lu, mais pas facturé ce mois-ci."""
    volume = float(releve.volume_facture if releve.volume_facture is not None else (releve.consommation or 0))
    return {
        'success': True,
        'montant_total': 0.0,
        'tarif_abonne_label': '',
        'detail': {
            'abonnement': 0.0, 'volume_consomme': float(releve.consommation or 0),
            'volume_carte_sociale': float(releve.volume_carte_sociale or 0),
            'volume_non_facture': float(releve.volume_non_facture or 0),
            'volume_facture': volume, 'volume_minimum': 0.0, 'volume_calcule': 0.0, 'tranches': [],
            'montant_volume': 0.0, 'montant_ht': 0.0, 'taxe_communale': 0.0, 'montant_arrondi': 0.0,
            'montant_ttc': 0.0, 'frais_mvola': None,
        },
        'periodique': {
            'facturable': False,
            'periodicite': contrat.periodicite,
            'periodicite_label': LIBELLES_PERIODICITE.get(contrat.periodicite, contrat.periodicite),
            'mois_cloture': contrat.mois_releve_cloture(),
        },
    }


def appliquer_resultat_au_releve(releve, resultat):
    """Recopie sur le relevé les champs propres à une facture périodique (appelé à la validation)."""
    p = resultat.get('periodique') if resultat else None
    if not p:
        releve.periodicite_facturation = ''
        releve.montant_ajustement = None
        releve.montant_periode_suivante = None
        releve.volume_prevu_periode = None
        releve.nb_mois_periode_suivante = None
        return
    releve.periodicite_facturation = p['periodicite']
    if p.get('facturable'):
        releve.montant_ajustement = Decimal(str(p['ajustement'])).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        # Somme déjà acquise pour la période à venir (avance + éventuel avoir reporté) : base du prochain ajustement
        releve.montant_periode_suivante = Decimal(str(p['avance_acquise_periode_suivante'])).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP)
        releve.volume_prevu_periode = p['volume_prevu_periode']
        releve.nb_mois_periode_suivante = p['nb_mois_periode_suivante']
    else:
        releve.montant_ajustement = None
        releve.montant_periode_suivante = None
        releve.volume_prevu_periode = None
        releve.nb_mois_periode_suivante = None


def prochaine_facture_periodique(contrat, aujourd_hui=None):
    """(annee, mois) de la prochaine facture : mois qui suit le prochain relevé de clôture."""
    aujourd_hui = aujourd_hui or date.today()
    for decalage in range(0, 13):
        total = aujourd_hui.year * 12 + (aujourd_hui.month - 1) + decalage
        annee, mois = divmod(total, 12)
        mois += 1
        if mois in contrat.mois_releve_cloture():
            facture = annee * 12 + (mois - 1) + 1
            fa, fm = divmod(facture, 12)
            return fa, fm + 1
    return None


def montant_estime_periode(point_eau, volume_mensuel, nb_mois, calcul_mensuel, date_ref=None):
    """Avance estimée (Ar) pour `nb_mois` au volume mensuel prévu, ou None si le tarif manque."""
    r = montant_pour_volume_mensuel(point_eau, volume_mensuel, date_ref or date.today(), calcul_mensuel)
    if not r.get('success'):
        return None
    return float(_d(r['montant_total']) * nb_mois)


def arrondir_prevision(volume_mensuel):
    """Prévision arrondie au dixième de m³ (évite les fausses précisions)."""
    return round(math.ceil(float(volume_mensuel) * 10) / 10, 1)


class EvaluateurTarif:
    """Valorise un volume mensuel (abonnement + tranches, arrondi 100 Ar supérieur) avec les tarifs actifs.

    Précharge les tarifs de quelques ouvrages en 2 requêtes : sert aux estimations en masse (liste des candidats),
    là où le calcul de facture unitaire (`_calculer_montant_mensuel_releve`) ferait des centaines de requêtes.
    Même règle que ce calcul : tarif dédié au type d'abonné s'il existe, sinon tarif ordinaire du type ; volume
    minimum facturé ; dernière tranche prolongée au-delà de sa borne.
    """

    def __init__(self, ouvrage_ids):
        from apps.ouvrages.models import TarifVolumetriqueTranche
        from .models import TarifVolumetrique
        self._tarifs = {}
        tarifs = list(TarifVolumetrique.objects.filter(
            ouvrage_id__in=list(ouvrage_ids), datefintarif__isnull=True, actif=True))
        tranches = {}
        for t in TarifVolumetriqueTranche.objects.filter(tarifvolumetrique__in=tarifs).order_by('tranchesuperieur'):
            tranches.setdefault(t.tarifvolumetrique_id, []).append((Decimal(t.tranchesuperieur), Decimal(t.tarif)))
        for t in tarifs:
            cle = (str(t.ouvrage_id), str(t.type_point_eau_id), t.typeabonne or None)
            self._tarifs.setdefault(cle, (
                Decimal(t.prixabonnement or 0), Decimal(str(t.volume_minimum_facture or 0)), tranches.get(t.id, []),
            ))

    def _tarif(self, point_eau):
        base = (str(point_eau.ouvrage_id), str(point_eau.type_point_eau_id))
        abonne = getattr(point_eau, 'typeabonne', None) or None
        return self._tarifs.get(base + (abonne,)) or self._tarifs.get(base + (None,))

    def montant_mensuel(self, point_eau, volume):
        """Montant d'un mois (Ar, Decimal) pour `volume` m³, ou None si aucun tarif ne s'applique."""
        tarif = self._tarif(point_eau)
        if tarif is None:
            return None
        abonnement, volume_minimum, tranches = tarif
        return montant_mensuel_tarif(abonnement, volume_minimum, tranches, volume)


def montant_mensuel_tarif(abonnement, volume_minimum, tranches, volume):
    """Cœur du calcul mensuel, sans accès base : `tranches` = [(borne_sup_m3, tarif_ar_m3)] triées."""
    volume = Decimal(str(volume or 0))
    if volume <= 0:
        a_facturer = volume_minimum if volume_minimum > 0 else Decimal('0')
    else:
        a_facturer = max(volume, volume_minimum)
    montant_volume = Decimal('0')
    reste = a_facturer
    borne_inf = Decimal('0')
    for borne_sup, prix in tranches:
        if reste <= 0:
            break
        dans_tranche = min(reste, borne_sup - borne_inf)
        if dans_tranche > 0:
            montant_volume += dans_tranche * prix
            reste -= dans_tranche
            borne_inf = borne_sup
    if reste > 0 and tranches:
        montant_volume += reste * tranches[-1][1]
    ht = Decimal(abonnement) + montant_volume
    return Decimal(math.ceil(float(ht) / 100) * 100)


def _geo(pe):
    parcelle = pe.parcelle
    village = parcelle.village if parcelle else None
    fokontany = village.fokontany if village else None
    commune = fokontany.commune if fokontany else None
    district = commune.district if commune else None
    region = district.region if district else None
    return {
        'village': village.nom_village if village else '',
        'commune': commune.nom_commune if commune else 'Commune non renseignée',
        'district': district.nom_district if district else 'District non renseigné',
        'region': region.nom_region if region else 'Région non renseignée',
    }


def estimer_factures(point_eau, volumes_mois, prevision_mensuelle, evaluateur):
    """Estimations d'avance (Ar) : annuelle, par trimestre (T1 à T4) et par semestre (S1, S2) selon le rythme réel.

    `volumes_mois` : {mois: m³} de l'année analysée. Un trimestre sans donnée reprend la prévision moyenne.
    Retourne (annuelle, [T1, T2, T3, T4], [montant mensuel valorisé par mois (None sans relevé)], [S1, S2]) ;
    les montants valent None si aucun tarif ne s'applique.
    """
    unitaire = evaluateur.montant_mensuel(point_eau, prevision_mensuelle)
    annuelle = float(unitaire * 12) if unitaire is not None else None
    trimestres = []
    for t in range(4):
        mois = [volumes_mois.get(m, 0) for m in range(3 * t + 1, 3 * t + 4)]
        actifs = [v for v in mois if v and v > 0]
        moyenne = sum(actifs) / len(actifs) if actifs else prevision_mensuelle
        mensuel = evaluateur.montant_mensuel(point_eau, moyenne)
        trimestres.append(float(mensuel * 3) if mensuel is not None else None)
    montants_mois = []
    for m in range(1, 13):
        v = volumes_mois.get(m, 0)
        montant = evaluateur.montant_mensuel(point_eau, v) if v and v > 0 else None
        montants_mois.append(float(montant) if montant is not None else None)
    semestres = []
    for s in range(2):
        mois = [volumes_mois.get(m, 0) for m in range(6 * s + 1, 6 * s + 7)]
        actifs = [v for v in mois if v and v > 0]
        moyenne = sum(actifs) / len(actifs) if actifs else prevision_mensuelle
        mensuel = evaluateur.montant_mensuel(point_eau, moyenne)
        semestres.append(float(mensuel * 6) if mensuel is not None else None)
    return annuelle, trimestres, montants_mois, semestres


def lister_candidats(points_eau_bp, volumes_pe_mois, seuil_moyenne=SEUIL_MOYENNE_M3_DEFAUT,
                     cv_max=CV_MAX_DEFAUT, min_mois=MIN_MOIS_DEFAUT, inclure_non_eligibles=False):
    """Branchements privés à faible consommation ET stable, candidats à la facturation périodique.

    `points_eau_bp` : points d'eau privés du périmètre ; `volumes_pe_mois` : {pe_id: {mois: m³}} de l'année
    analysée. Exclut les branchements institutionnels et les branchements coupés. Périodicité suggérée :
    annuelle si très stable (cv <= 60 % du maximum) sur 11 mois ou plus, sinon trimestrielle.
    Chaque ligne porte sa géographie (région, district, commune, ouvrage), ses volumes et montants mensuels
    (graphique de stabilité) et les estimations d'avance annuelle et trimestrielles. Triés du plus stable au moins.
    """
    from .models import ContratFacturationPeriodique
    ids = [pe.id for pe in points_eau_bp]
    contrats = contrats_actifs_par_point(ids)
    proposes = {
        str(c.point_eau_id): c for c in ContratFacturationPeriodique.objects.filter(
            point_eau_id__in=ids, statut='propose')
    }
    refus = {}
    for c in ContratFacturationPeriodique.objects.filter(point_eau_id__in=ids, statut='refuse').order_by('date_reponse', 'updated_at'):
        refus[str(c.point_eau_id)] = c  # le plus récent l'emporte
    retenus = []
    for pe in points_eau_bp:
        if getattr(pe, 'typeabonne', None) == 'institutionnel' or getattr(pe, 'datearretbranchement', None):
            continue
        mesures = evaluer_stabilite(
            (volumes_pe_mois.get(str(pe.id)) or {}).values(), seuil_moyenne, cv_max, min_mois,
        )
        if not mesures or (not mesures['eligible'] and not inclure_non_eligibles):
            continue
        retenus.append((pe, mesures))

    evaluateur = EvaluateurTarif({pe.ouvrage_id for pe, _ in retenus if pe.ouvrage_id})
    lignes = []
    for pe, mesures in retenus:
        pe_id = str(pe.id)
        geo = _geo(pe)
        volumes_mois = volumes_pe_mois.get(pe_id) or {}
        periodicite = 'annuelle' if (mesures['cv'] <= cv_max * 0.6 and mesures['nb_mois'] >= 11) else 'trimestrielle'
        prevision = arrondir_prevision(mesures['moyenne'])
        annuelle, trimestres, montants_mois, semestres = estimer_factures(pe, volumes_mois, prevision, evaluateur)
        contrat = contrats.get(pe_id)
        propose = proposes.get(pe_id)
        existant = contrat or propose
        lignes.append({
            'id': pe_id,
            'nom': pe.nomabonne or pe.code_point_eau or '-',
            'idxls': pe.idxls or '',
            'ouvrage': pe.ouvrage.nom_ouvrage if pe.ouvrage else '-',
            'ouvrage_id': str(pe.ouvrage_id or ''),
            'village': geo['village'], 'commune': geo['commune'],
            'district': geo['district'], 'region': geo['region'],
            'moyenne': mesures['moyenne'],
            'ecart_type': mesures['ecart_type'],
            'cv': mesures['cv'],
            'cv_pct': int(round(mesures['cv'] * 100)),
            'nb_mois': mesures['nb_mois'],
            'eligible': mesures['eligible'],
            'periodicite_suggeree': periodicite,
            'prevision_mensuelle': prevision,
            'prevision_trimestre': round(prevision * 3, 1),
            'prevision_semestre': round(prevision * 6, 1),
            'prevision_annee': round(prevision * 12, 1),
            'est_annuelle': annuelle,
            'est_trimestres': trimestres,
            'est_semestres': semestres,
            'volumes_mois': [round(float(volumes_mois.get(m, 0) or 0), 2) for m in range(1, 13)],
            'montants_mois': montants_mois,
            'statut_contrat': 'actif' if contrat else ('propose' if propose else ''),
            'periodicite_contrat': existant.periodicite if existant else '',
            'refus': ({'date': refus[pe_id].date_reponse.isoformat() if refus[pe_id].date_reponse else '',
                       'motif': refus[pe_id].get_motif_refus_display()} if pe_id in refus and not existant else None),
        })
    lignes.sort(key=lambda l: (l['cv'], l['moyenne'], l['ouvrage'].lower(), l['nom'].lower()))
    return lignes


def grouper_par_geographie(lignes):
    """Région > district > commune > ouvrage > lignes (ordre alphabétique, lignes du plus stable au moins)."""
    arbre = {}
    for l in lignes:
        arbre.setdefault(l['region'], {}).setdefault(l['district'], {}).setdefault(l['commune'], {}) \
            .setdefault((l['ouvrage_id'], l['ouvrage']), []).append(l)
    return [
        {'nom': region, 'nb': sum(len(v) for d in districts.values() for c in d.values() for v in c.values()),
         'districts': [
            {'nom': district, 'nb': sum(len(v) for c in communes.values() for v in c.values()),
             'communes': [
                {'nom': commune, 'nb': sum(len(v) for v in ouvrages.values()),
                 'ouvrages': [
                    {'ouvrage_id': oid, 'nom': onom, 'nb': len(rows), 'lignes': rows}
                    for (oid, onom), rows in sorted(ouvrages.items(), key=lambda kv: kv[0][1].lower())
                 ]}
                for commune, ouvrages in sorted(communes.items())
             ]}
            for district, communes in sorted(districts.items())
         ]}
        for region, districts in sorted(arbre.items())
    ]
