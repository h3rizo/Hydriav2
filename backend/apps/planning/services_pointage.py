"""Pointage GPS des employés : validation temporelle + spatiale, suivi et rapport.

Règles (cf. CLAUDE.md, section timezone) : tout l'horaire est évalué en heure de
Madagascar ; le filtre par jour se fait par bornes de datetime aware, jamais par
extraction SQL de la date.
"""
import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Optional

import pytz
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import ABSENCE_PLANNING_TACHE_LABELS, _normalize_planning_guard_label
from .models_pointage import PointageGPS
from .services_lecture import MODELES, champ, liens_activite, requete
from .services_missions import jour as jour_activite, statut_commun, valeur, valeur_id

tz_madagascar = pytz.timezone('Indian/Antananarivo')

DISTANCE_MAX_M = 3000.0
PRECISION_MAX_M = 100.0
# Horodatage d'un pointage hors ligne : toléré tant qu'il est plausible.
HORS_LIGNE_MAX_AGE = timedelta(hours=72)
HORS_LIGNE_MAX_FUTUR = timedelta(minutes=5)

# (type, début, fin inclus, champ de l'activité déclaré à l'avance, libellé)
CRENEAUX = [
    (PointageGPS.TYPE_MATIN, time(10, 0), time(12, 0), 'prevu_matinee', 'Matinée'),
    (PointageGPS.TYPE_APREM, time(15, 0), time(18, 0), 'prevu_apres_midi', 'Après-midi'),
    (PointageGPS.TYPE_NUIT, time(19, 0), time(21, 0), 'prevu_nuitee', 'Nuitée'),
]
CRENEAU_PAR_TYPE = {c[0]: c for c in CRENEAUX}


# --------------------------------------------------------------------------- #
#  Outils purs
# --------------------------------------------------------------------------- #
def haversine_m(lat1, lng1, lat2, lng2) -> float:
    """Distance orthodromique en mètres."""
    r = 6371008.8
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = p2 - p1
    dlmb = math.radians(float(lng2) - float(lng1))
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def creneau_pour(heure: time) -> Optional[str]:
    for type_, debut, fin, _champ, _label in CRENEAUX:
        if debut <= heure <= fin:
            return type_
    return None


def _formater_distance(metres: float) -> str:
    return f"{metres / 1000:.1f} km".replace('.', ',') if metres >= 1000 else f"{int(round(metres))} m"


def _nom(employe) -> str:
    return employe.surnom or employe.nom_affichage or ''


def _bornes_jour(jour):
    debut = tz_madagascar.localize(datetime.combine(jour, time.min))
    return debut, debut + timedelta(days=1)


# --------------------------------------------------------------------------- #
#  Activités (tables métier) / villages
# --------------------------------------------------------------------------- #
def _activites_employe(employe, debut, fin):
    """Activités non annulées de l'employé (titulaire ou participant) sur [debut, fin[, toutes tables.

    Objets métier (Reparation, SuiviOuvrage...), triés par début puis création. Photos jamais chargées."""
    resultat = []
    for table, modele in MODELES.items():
        colonnes = {f.name for f in modele._meta.get_fields() if getattr(f, 'concrete', False)}
        c_cible = champ(table, 'cible_point_eau')
        relations = ['ouvrage__type_ouvrage']
        differes = [champ(table, 'photo'), 'ouvrage__photo']
        if c_cible in colonnes:
            relations.append(f'{c_cible}__parcelle')
            differes += [f'{c_cible}__photos', f'{c_cible}__parcelle__photo', f'{c_cible}__parcelle__photos']
        qs = (requete(table, debut=debut, fin=fin, employe=employe, exclure_annulees=True)
              .select_related(*relations).defer(*differes))
        resultat += list(qs)
    resultat.sort(key=lambda a: (valeur(a, 'date_debut'), a.created_at))
    return resultat


def plannings_du_jour(employe, jour):
    """Activités du jour (Madagascar) de l'employé : objets métier (nom gardé pour les appelants)."""
    debut, fin = _bornes_jour(jour)
    return _activites_employe(employe, debut, fin)


def _activite_display(activite):
    if activite.fiche_poste_id:
        return activite.fiche_poste.tache
    if activite.type_activite_id:
        return activite.type_activite.nomtype
    return "Activité non définie"


def _ouvrage_nom(activite):
    return (activite.ouvrage.nom_ouvrage or '') if activite.ouvrage_id else ''


def planning_est_absence(planning) -> bool:
    """Activité d'absence (congé, repos, repos médical, jour férié, récupération) : l'employé n'est pas sur le terrain,
    il ne pointe pas et un éventuel pointage n'est jamais pris en compte (ni rapport, ni indemnité).
    Toute activité de la table des congés en est une ; ailleurs, la tâche ou le type d'activité le dit."""
    if getattr(getattr(planning, '_meta', None), 'db_table', '') == 'activites_conge':
        return True
    fiche = getattr(planning, 'fiche_poste', None) if getattr(planning, 'fiche_poste_id', None) else None
    type_activite = getattr(planning, 'type_activite', None) if getattr(planning, 'type_activite_id', None) else None
    for libelle in (getattr(fiche, 'tache', None), getattr(type_activite, 'nomtype', None)):
        if _normalize_planning_guard_label(libelle) in ABSENCE_PLANNING_TACHE_LABELS:
            return True
    return False


def pointage_applicable(planning) -> bool:
    """Le pointage GPS ne s'applique pas aux activités d'absence (`planning_est_absence`), ni aux activités sur un
    ouvrage dont le type « n'existe pas » physiquement (TypeOuvrage.existe=False : Bureau, Terrain,
    Potentiel, Suspendu, Travaux en cours…). Activité sans ouvrage : pointage possible."""
    if planning_est_absence(planning):
        return False
    ouvrage = getattr(planning, 'ouvrage', None)
    type_ouvrage = getattr(ouvrage, 'type_ouvrage', None) if ouvrage is not None else None
    return type_ouvrage is None or bool(type_ouvrage.existe)


def villages_du_planning(planning):
    """Villages de l'activité : celui du point d'eau ciblé, sinon tous ceux de l'ouvrage."""
    from apps.billing.models import PointEau
    from apps.geography.models import Village

    ids = set()
    cible = valeur(planning, 'cible_point_eau')  # absent des absences (congés) : None
    if cible is not None and cible.parcelle is not None and cible.parcelle.village_id:
        ids.add(cible.parcelle.village_id)
    elif planning.ouvrage_id:
        ids.update(
            PointEau.objects.filter(ouvrage_id=planning.ouvrage_id, parcelle__village__isnull=False)
            .values_list('parcelle__village_id', flat=True).distinct()
        )
    return list(Village.objects.filter(id__in=ids).defer('photo', 'photos')) if ids else []


def _avec_coordonnees(villages):
    return [v for v in villages if v.latitude is not None and v.longitude is not None]


# --------------------------------------------------------------------------- #
#  Hiérarchie
# --------------------------------------------------------------------------- #
def subordonnes_ids(employe, jour=None):
    """IDs de tous les subordonnés, directs et indirects (relations actives à `jour`)."""
    from apps.employees.models import HierarchieEmploye

    jour = jour or timezone.localdate()
    vus = {employe.id}
    frontiere = [employe.id]
    resultat = []
    while frontiere:
        lignes = (
            HierarchieEmploye.objects.filter(superieur_id__in=frontiere, date_debut__lte=jour)
            .filter(Q(date_fin__isnull=True) | Q(date_fin__gte=jour))
            .values_list('employe_id', flat=True)
        )
        frontiere = []
        for eid in lignes:
            if eid not in vus:
                vus.add(eid)
                resultat.append(eid)
                frontiere.append(eid)
    return resultat


# --------------------------------------------------------------------------- #
#  Enregistrement d'un pointage
# --------------------------------------------------------------------------- #
def _liens(activite):
    """activite_id du pointage (unicité sur (activite, type_pointage) depuis planning/0086)."""
    return liens_activite(getattr(activite, 'id', None))


CODE_IGNORE = 'ignore'          # pointage automatique hors créneau : rien n'est enregistré


@dataclass
class ResultatPointage:
    pointage: Optional[PointageGPS]
    ok: bool
    code: str
    message: str
    distance_m: Optional[float] = None
    deja_pointe: bool = False


def _refuser(employe, statut, message, *, ts, hors_ligne, local_uuid, latitude, longitude,
             precision_m, simule, type_=None, planning=None, distance_m=None, village=None,
             automatique=False):
    p = PointageGPS.objects.create(
        employe=employe, **_liens(planning), village_retenu=village, timestamp=ts,
        latitude=latitude, longitude=longitude, precision_m=precision_m, distance_m=distance_m,
        type_pointage=type_, statut_validation=statut, hors_ligne=hors_ligne,
        position_simulee=simule, local_uuid=local_uuid, automatique=automatique,
    )
    return ResultatPointage(p, False, statut, message, distance_m)


def creneau_deja_valide(employe, jour, type_) -> Optional[PointageGPS]:
    """Pointage valide de l'employé pour ce créneau ce jour-là (manuel ou automatique), sinon None."""
    debut, fin = _bornes_jour(jour)
    return (PointageGPS.objects.filter(
        employe=employe, type_pointage=type_, statut_validation=PointageGPS.STATUT_VALIDE,
        timestamp__gte=debut, timestamp__lt=fin).order_by('timestamp').first())


def enregistrer_pointage(employe, latitude, longitude, precision_m=None, position_simulee=False,
                         captured_at=None, local_uuid=None, automatique=False) -> ResultatPointage:
    """Valide et enregistre un pointage. `captured_at` (aware) = capture hors ligne.

    Idempotent sur `local_uuid` : une resynchronisation renvoie le résultat déjà connu.
    Toute tentative est conservée, y compris les refus.

    `automatique=True` : pointage de fond du téléphone (toutes les heures). Mêmes règles de
    validité que le pointage manuel (créneau horaire, distance au village de l'activité, précision),
    avec deux différences pour ne pas polluer l'audit : une tentative hors créneau n'enregistre
    rien (code `ignore`), et un créneau déjà validé (par un pointage manuel ou automatique)
    renvoie le pointage existant sans nouvelle ligne.
    """
    if local_uuid:
        existant = PointageGPS.objects.filter(local_uuid=local_uuid).first()
        if existant:
            ok = existant.statut_validation == PointageGPS.STATUT_VALIDE
            return ResultatPointage(existant, ok, existant.statut_validation,
                                    "Pointage déjà synchronisé.", existant.distance_m, deja_pointe=ok)

    maintenant = timezone.now()
    hors_ligne = captured_at is not None
    ts = captured_at if hors_ligne else maintenant
    commun = dict(ts=ts, hors_ligne=hors_ligne, local_uuid=local_uuid, latitude=latitude,
                  longitude=longitude, precision_m=precision_m, simule=position_simulee,
                  automatique=automatique)

    if automatique:
        if hors_ligne and not (maintenant - HORS_LIGNE_MAX_AGE <= ts <= maintenant + HORS_LIGNE_MAX_FUTUR):
            return ResultatPointage(None, False, CODE_IGNORE, "Horodatage incohérent : ignoré.")
        local_auto = ts.astimezone(tz_madagascar)
        type_auto = creneau_pour(local_auto.time())
        if type_auto is None:
            return ResultatPointage(None, False, CODE_IGNORE, "Hors créneau de pointage : ignoré.")
        deja = creneau_deja_valide(employe, local_auto.date(), type_auto)
        if deja is not None:
            return ResultatPointage(deja, True, PointageGPS.STATUT_VALIDE,
                                    f"{CRENEAU_PAR_TYPE[type_auto][4]} déjà pointée.", deja.distance_m,
                                    deja_pointe=True)

    # 1. Position exploitable ?
    try:
        lat, lng = float(latitude), float(longitude)
        coords_valides = -90 <= lat <= 90 and -180 <= lng <= 180
    except (TypeError, ValueError):
        coords_valides = False
    if not coords_valides:
        commun.update(latitude=None, longitude=None)
        return _refuser(employe, PointageGPS.STATUT_REFUSE_GPS, "Position GPS invalide. Réessayez.", **commun)
    if position_simulee:
        return _refuser(employe, PointageGPS.STATUT_REFUSE_GPS,
                        "Position simulée détectée : désactivez l'application de fausse position.", **commun)
    if precision_m is not None and precision_m > PRECISION_MAX_M:
        return _refuser(employe, PointageGPS.STATUT_REFUSE_GPS,
                        f"Signal GPS trop imprécis (±{int(precision_m)} m). Sortez à découvert et réessayez.", **commun)

    # 2. Créneau horaire (heure de Madagascar)
    if hors_ligne and not (maintenant - HORS_LIGNE_MAX_AGE <= ts <= maintenant + HORS_LIGNE_MAX_FUTUR):
        return _refuser(employe, PointageGPS.STATUT_REFUSE_HORAIRE,
                        "Horodatage de l'appareil incohérent : pointage hors ligne rejeté.", **commun)
    local = ts.astimezone(tz_madagascar)
    type_ = creneau_pour(local.time())
    if type_ is None:
        return _refuser(
            employe, PointageGPS.STATUT_REFUSE_HORAIRE,
            "Pointage impossible à cette heure. Créneaux : matinée 10h-12h, après-midi 15h-18h, nuitée 19h-21h.",
            **commun)
    commun['type_'] = type_

    # 3. Activités du jour (tables métier)
    activites_jour = plannings_du_jour(employe, local.date())
    if not activites_jour:
        return _refuser(employe, PointageGPS.STATUT_REFUSE_SANS_PLANNING,
                        "Aucun planning enregistré pour vous aujourd'hui.", **commun)
    activites_jour = [pl for pl in activites_jour if pointage_applicable(pl)]
    if not activites_jour:
        return _refuser(employe, PointageGPS.STATUT_REFUSE_SANS_PLANNING,
                        "Pas de pointage aujourd'hui : vos activités sont sur des ouvrages sans pointage "
                        "(bureau, terrain, ouvrage suspendu…).", **commun)

    # 4. Distance au(x) village(s) de chaque planning
    champ_prevu = CRENEAU_PAR_TYPE[type_][3]
    candidats = []  # (planning, village, distance)
    sans_coord = None
    for pl in activites_jour:
        villages = _avec_coordonnees(villages_du_planning(pl))
        if not villages:
            sans_coord = sans_coord or pl
            continue
        village, dist = min(
            ((v, haversine_m(lat, lng, v.latitude, v.longitude)) for v in villages), key=lambda x: x[1])
        candidats.append((pl, village, dist))

    if not candidats:
        return _refuser(employe, PointageGPS.STATUT_REFUSE_SANS_COORD,
                        "Les coordonnées GPS du village de votre planning ne sont pas renseignées. "
                        "Votre supérieur en est informé.", planning=sans_coord, **commun)

    proches = [c for c in candidats if c[2] <= DISTANCE_MAX_M]
    if not proches:
        pl, village, dist = min(candidats, key=lambda c: c[2])
        return _refuser(employe, PointageGPS.STATUT_REFUSE_DISTANCE,
                        f"Vous êtes à {_formater_distance(dist)} du site ({village.nom_village}). "
                        f"Rapprochez-vous à moins de 3 km pour pointer.",
                        planning=pl, distance_m=dist, village=village, **commun)

    # Préfère le planning où ce créneau est déclaré, puis le plus proche.
    pl, village, dist = min(proches, key=lambda c: (not getattr(c[0], champ_prevu), c[2]))

    deja = PointageGPS.objects.filter(
        activite_id=pl.id, type_pointage=type_, statut_validation=PointageGPS.STATUT_VALIDE).first()
    if deja is not None:
        return ResultatPointage(deja, True, PointageGPS.STATUT_VALIDE,
                                f"{CRENEAU_PAR_TYPE[type_][4]} déjà pointée.", deja.distance_m, deja_pointe=True)
    try:
        with transaction.atomic():
            p = PointageGPS.objects.create(
                employe=employe, **_liens(pl), village_retenu=village, timestamp=ts,
                latitude=latitude, longitude=longitude, precision_m=precision_m, distance_m=dist,
                type_pointage=type_, statut_validation=PointageGPS.STATUT_VALIDE,
                hors_ligne=hors_ligne, position_simulee=False, local_uuid=local_uuid,
                automatique=automatique,
            )
            # Pointer vaut déclaration : la case « prévu » du créneau est cochée automatiquement
            # (l'app ne demande plus de cocher avant de pointer).
            if not getattr(pl, champ_prevu):
                setattr(pl, champ_prevu, True)
                pl.save(update_fields=[champ_prevu, 'updated_at'])
    except IntegrityError:
        # Créneau déjà pointé sur cette activité (contrainte partielle) : on renvoie l'existant.
        existant = PointageGPS.objects.get(
            activite_id=pl.id, type_pointage=type_, statut_validation=PointageGPS.STATUT_VALIDE)
        return ResultatPointage(existant, True, PointageGPS.STATUT_VALIDE,
                                f"{CRENEAU_PAR_TYPE[type_][4]} déjà pointée.", existant.distance_m,
                                deja_pointe=True)

    return ResultatPointage(p, True, PointageGPS.STATUT_VALIDE,
                            f"{CRENEAU_PAR_TYPE[type_][4]} pointée ({village.nom_village}, "
                            f"à {_formater_distance(dist)}).", dist)


# --------------------------------------------------------------------------- #
#  Suivi (jour) — employé et supérieurs
# --------------------------------------------------------------------------- #
def _statut_creneau(jour, prevu, valide, debut, fin, maintenant_local):
    if valide:
        return 'ok'
    if not prevu:
        return 'non_prevu'
    if jour < maintenant_local.date():
        return 'manque'
    if jour > maintenant_local.date():
        return 'a_venir'
    heure = maintenant_local.time()
    if heure > fin:
        return 'manque'
    return 'en_cours' if heure >= debut else 'a_venir'


def synthese_employe_jour(employe, jour, maintenant=None):
    """Plannings du jour avec l'état de chaque créneau : ok / manque / en_cours / a_venir / non_prevu."""
    maintenant_local = (maintenant or timezone.now()).astimezone(tz_madagascar)
    activites_jour = plannings_du_jour(employe, jour)
    valides = {}
    if activites_jour:
        for p in PointageGPS.objects.filter(
                activite_id__in=[pl.id for pl in activites_jour], statut_validation=PointageGPS.STATUT_VALIDE):
            valides[(p.activite_id, p.type_pointage)] = p

    items = []
    for pl in activites_jour:
        villages = villages_du_planning(pl)
        requis = pointage_applicable(pl)
        creneaux = []
        for type_, debut, fin, champ_prevu, label in CRENEAUX:
            pointage = valides.get((pl.id, type_))
            prevu = requis and bool(getattr(pl, champ_prevu))
            creneaux.append({
                'type': type_,
                'label': label,
                'prevu': prevu,
                'fenetre': f"{debut:%Hh%M}-{fin:%Hh%M}",
                'statut': (_statut_creneau(jour, prevu, pointage, debut, fin, maintenant_local)
                           if requis or pointage else 'non_requis'),
                'heure': pointage.timestamp.astimezone(tz_madagascar).strftime('%H:%M') if pointage else None,
                'hors_ligne': bool(pointage and pointage.hors_ligne),
                'automatique': bool(pointage and pointage.automatique),
            })
        items.append({
            'planning_id': str(pl.id),
            # Seul le propriétaire du planning peut déclarer ses créneaux prévus.
            'proprietaire': valeur_id(pl, 'employe') == employe.id,
            # Pas de pointage sur un ouvrage de type « n'existe pas » (bureau, terrain…).
            'pointage_requis': requis,
            'type_ouvrage': (pl.ouvrage.type_ouvrage.nom_type_ouvrage
                             if pl.ouvrage_id and pl.ouvrage.type_ouvrage_id else ''),
            # Activité validée : ni annulation, ni changement d'activité ou d'ouvrage
            # (seuls la date et l'employé peuvent changer).
            'valide': bool(valeur(pl, 'est_validee')),
            'date': jour_activite(pl).isoformat(),
            'employe_id': str(valeur_id(pl, 'employe')) if valeur_id(pl, 'employe') else '',
            'activite': _activite_display(pl),
            'ouvrage': _ouvrage_nom(pl),
            # Valeurs actuelles, pour que l'app puisse modifier le planning depuis Pointage
            # (POST /plannings/api/mobile/planning/enregistrer/ réécrit tous ces champs).
            'ouvrage_id': str(pl.ouvrage_id) if pl.ouvrage_id else '',
            'fiche_poste_id': str(pl.fiche_poste_id) if pl.fiche_poste_id else '',
            'statut': statut_commun(pl) or 'en_cours',
            'remarque': pl.remarque or '',
            'villages': [
                {'id': str(v.id), 'nom': v.nom_village,
                 'lat': float(v.latitude) if v.latitude is not None else None,
                 'lng': float(v.longitude) if v.longitude is not None else None}
                for v in villages
            ],
            'creneaux': creneaux,
        })
    return items


def synthese_equipe_jour(employe, jour, maintenant=None):
    """Synthèse de l'employé + de tous ses subordonnés (directs et indirects)."""
    from apps.employees.models import Employe

    ids = subordonnes_ids(employe, jour)
    equipe = [employe] + list(Employe.objects.filter(id__in=ids).order_by('surnom'))
    lignes = []
    for e in equipe:
        activites_jour = synthese_employe_jour(e, jour, maintenant)
        creneaux = [c for pl in activites_jour for c in pl['creneaux']]
        lignes.append({
            'employe_id': str(e.id),
            'surnom': _nom(e),
            'moi': e.id == employe.id,
            'plannings': activites_jour,
            'nb_prevus': sum(1 for c in creneaux if c['prevu']),
            'nb_ok': sum(1 for c in creneaux if c['statut'] == 'ok'),
            'nb_manques': sum(1 for c in creneaux if c['statut'] == 'manque'),
        })
    return lignes


def calendrier_prevus(employe, jour_debut, nb_jours=8):
    """Créneaux déclarés prévus pour les `nb_jours` jours à partir de `jour_debut`.

    Sert aux rappels locaux du téléphone : `[{'date': 'AAAA-MM-JJ', 'matin': bool, ...}]`.
    Un jour sans aucun créneau prévu est omis.
    """
    resultat = []
    for i in range(nb_jours):
        jour = jour_debut + timedelta(days=i)
        activites_jour = plannings_du_jour(employe, jour)
        prevus = {
            type_: any(getattr(pl, champ_prevu) for pl in activites_jour if pointage_applicable(pl))
            for type_, _d, _f, champ_prevu, _l in CRENEAUX
        }
        if any(prevus.values()):
            resultat.append({'date': jour.isoformat(), **prevus})
    return resultat


# --------------------------------------------------------------------------- #
#  Rappels de créneau (commande rappel_pointage, tâches Celery)
# --------------------------------------------------------------------------- #
def employes_a_rappeler(type_creneau, jour):
    """{employe_id: Employe} des titulaires d'une activité du jour où ce créneau est déclaré
    prévu et pas encore pointé. Pas de rappel pour un ouvrage sans pointage (TypeOuvrage.existe=False)."""
    champ_prevu = CRENEAU_PAR_TYPE[type_creneau][3]
    debut, fin = _bornes_jour(jour)
    activites = []  # (id, employe_id, employe)
    for table in MODELES:
        c_emp = champ(table, 'employe')
        qs = (requete(table, debut=debut, fin=fin, exclure_annulees=True, avec_relations=False)
              .filter(**{champ_prevu: True, f'{c_emp}__isnull': False})
              .exclude(ouvrage__type_ouvrage__existe=False)
              .select_related(f'{c_emp}__user').defer(champ(table, 'photo')))
        activites += [(a.id, getattr(a, f'{c_emp}_id'), getattr(a, c_emp)) for a in qs]
    deja = set(PointageGPS.objects.filter(
        activite_id__in=[a[0] for a in activites], type_pointage=type_creneau,
        statut_validation=PointageGPS.STATUT_VALIDE).values_list('activite_id', flat=True))
    a_rappeler = {}
    for activite_id, employe_id, employe in activites:
        if activite_id not in deja:
            a_rappeler.setdefault(employe_id, employe)
    return a_rappeler


def envoyer_rappels_creneau(type_creneau: str) -> dict:
    """Envoie le rappel du créneau `type_creneau` (matin/aprem/nuit) aux employés concernés.

    Un seul rappel par employé même s'il a plusieurs activités ce jour-là."""
    import logging

    from django.core.mail import send_mail

    logger = logging.getLogger(__name__)
    if type_creneau not in CRENEAU_PAR_TYPE:
        raise ValueError(f"Créneau inconnu : {type_creneau}")
    _t, debut, fin, _champ, label = CRENEAU_PAR_TYPE[type_creneau]
    jour = timezone.now().astimezone(tz_madagascar).date()
    titre = f"Pointage {label.lower()}"
    corps = f"N'oubliez pas de pointer votre position entre {debut:%Hh%M} et {fin:%Hh%M}."
    envoyes = 0
    for employe in employes_a_rappeler(type_creneau, jour).values():
        try:
            from apps.messaging.models import DeviceToken
            from apps.messaging.push import send_push_to_employe

            if DeviceToken.objects.filter(employe=employe, actif=True).exists():
                send_push_to_employe(employe, titre, corps, data={'type': 'pointage', 'creneau': type_creneau})
            else:
                email = getattr(getattr(employe, 'user', None), 'email', None)
                if email:
                    send_mail(titre, corps, None, [email], fail_silently=True)
            envoyes += 1
        except Exception:  # un échec ne doit jamais bloquer les autres employés
            logger.exception("Rappel pointage échoué pour employe=%s", employe.id)
    return {'creneau': type_creneau, 'employes_rappeles': envoyes}


# --------------------------------------------------------------------------- #
#  Rapport mensuel par employé
# --------------------------------------------------------------------------- #
def _etat_rapport(prevu, pointage):
    if pointage:
        return 'OK'
    return 'Non OK' if prevu else '—'


def rapport_mensuel(employe, annee, mois):
    """Lignes du rapport : Date, Village(s), Activité, Matinée, Après-midi, Nuitée, Total validés."""
    debut = tz_madagascar.localize(datetime(annee, mois, 1))
    fin = tz_madagascar.localize(datetime(annee + (mois == 12), (mois % 12) + 1, 1))
    activites_jour = _activites_employe(employe, debut, fin)
    valides = {
        (p.activite_id, p.type_pointage): p
        for p in PointageGPS.objects.filter(
            activite_id__in=[pl.id for pl in activites_jour], statut_validation=PointageGPS.STATUT_VALIDE)
    }
    lignes = []
    for pl in activites_jour:
        requis = pointage_applicable(pl)
        absence = planning_est_absence(pl)
        # Une activité d'absence ignore tout pointage, même validé par erreur.
        etats = {t: _etat_rapport(requis and getattr(pl, champ_prevu), None if absence else valides.get((pl.id, t)))
                 for t, _d, _f, champ_prevu, _l in CRENEAUX}
        lignes.append({
            'date': jour_activite(pl),
            'villages': '—' if absence else (', '.join(sorted(v.nom_village for v in villages_du_planning(pl))) or '—'),
            'activite': _activite_display(pl),
            'absence': absence,
            'matin': etats[PointageGPS.TYPE_MATIN],
            'aprem': etats[PointageGPS.TYPE_APREM],
            'nuit': etats[PointageGPS.TYPE_NUIT],
            'total_valides': 0 if absence else sum(1 for t, *_ in CRENEAUX if (pl.id, t) in valides),
        })
    return lignes


def calculer_fiche_indemnite(lignes, tarif_demi_journee, tarif_nuitee):
    """Fiche d'indemnité du mois à partir des lignes de `rapport_mensuel`.

    Seuls les pointages VALIDÉS sont indemnisés : une demi-journée par matinée ou après-midi
    validé, une nuitée par nuit validée. Les jours sans pointage validé ne figurent pas au détail.
    """
    from decimal import Decimal

    tarif_dj, tarif_nuit = Decimal(tarif_demi_journee or 0), Decimal(tarif_nuitee or 0)
    detail = []
    for l in lignes:
        demi = (l['matin'] == 'OK') + (l['aprem'] == 'OK')
        nuits = 1 if l['nuit'] == 'OK' else 0
        if not (demi or nuits):
            continue
        detail.append({
            **l, 'demi_journees': demi, 'nuitees': nuits,
            'montant': demi * tarif_dj + nuits * tarif_nuit,
        })
    nb_demi = sum(d['demi_journees'] for d in detail)
    nb_nuits = sum(d['nuitees'] for d in detail)
    prevus = sum(1 for l in lignes for k in ('matin', 'aprem', 'nuit') if l[k] in ('OK', 'Non OK'))
    valides = sum(1 for l in lignes for k in ('matin', 'aprem', 'nuit') if l[k] == 'OK')
    return {
        'detail': detail,
        'tarif_demi_journee': tarif_dj,
        'tarif_nuitee': tarif_nuit,
        'nb_demi_journees': nb_demi,
        'nb_nuitees': nb_nuits,
        'montant_demi_journees': nb_demi * tarif_dj,
        'montant_nuitees': nb_nuits * tarif_nuit,
        'montant_total': nb_demi * tarif_dj + nb_nuits * tarif_nuit,
        'creneaux_prevus': prevus,
        'creneaux_non_pointes': prevus - valides,
    }


def planning_consolide(lignes, tarif_demi_journee, tarif_nuitee):
    """Planning consolidé du mois (à imprimer) : TOUS les jours planifiés, avec pour chacun les pointages réussis et le montant
    de l'indemnité. Un jour d'absence (congé, repos…) est listé comme tel, sans pointage ni montant.

    Les montants suivent `calculer_fiche_indemnite` (une demi-journée par matinée/après-midi validé, une nuitée par nuit validée).
    """
    from decimal import Decimal

    tarif_dj, tarif_nuit = Decimal(tarif_demi_journee or 0), Decimal(tarif_nuitee or 0)
    jours = []
    for l in lignes:
        absence = bool(l.get('absence'))
        demi = 0 if absence else (l['matin'] == 'OK') + (l['aprem'] == 'OK')
        nuits = 0 if absence else (1 if l['nuit'] == 'OK' else 0)
        jours.append({**l, 'absence': absence, 'demi_journees': demi, 'nuitees': nuits,
                      'montant': demi * tarif_dj + nuits * tarif_nuit})
    nb_demi = sum(j['demi_journees'] for j in jours)
    nb_nuits = sum(j['nuitees'] for j in jours)
    prevus = sum(1 for j in jours if not j['absence'] for k in ('matin', 'aprem', 'nuit') if j[k] in ('OK', 'Non OK'))
    valides = nb_demi + nb_nuits
    return {
        'jours': jours,
        'tarif_demi_journee': tarif_dj,
        'tarif_nuitee': tarif_nuit,
        'nb_demi_journees': nb_demi,
        'nb_nuitees': nb_nuits,
        'montant_demi_journees': nb_demi * tarif_dj,
        'montant_nuitees': nb_nuits * tarif_nuit,
        'montant_total': nb_demi * tarif_dj + nb_nuits * tarif_nuit,
        'nb_jours': len(jours),
        'nb_jours_absence': sum(1 for j in jours if j['absence']),
        'creneaux_prevus': prevus,
        'creneaux_valides': valides,
        'creneaux_non_pointes': prevus - valides,
    }


# --------------------------------------------------------------------------- #
#  Consultation des pointages automatiques
# --------------------------------------------------------------------------- #
LIBELLES_STATUT = dict(PointageGPS.STATUT_CHOICES)


def pointages_automatiques(employe, jour_debut, jour_fin):
    """Pointages automatiques de l'employé entre deux jours inclus (heure de Madagascar), récents d'abord.

    Chaque ligne : jour, créneau, heure, statut (valide ou motif de refus), village et distance.
    `reussi=True` : ce créneau compte comme pointage réussi.
    """
    debut, _ = _bornes_jour(jour_debut)
    _, fin = _bornes_jour(jour_fin)
    qs = (PointageGPS.objects.filter(employe=employe, automatique=True, timestamp__gte=debut, timestamp__lt=fin)
          .select_related('village_retenu').order_by('-timestamp'))
    lignes = []
    for p in qs:
        local = p.timestamp.astimezone(tz_madagascar)
        creneau = CRENEAU_PAR_TYPE.get(p.type_pointage)
        lignes.append({
            'id': str(p.id),
            'date': local.date().isoformat(),
            'heure': local.strftime('%H:%M'),
            'type': p.type_pointage,
            'creneau': creneau[4] if creneau else '',
            'statut': p.statut_validation,
            'libelle': LIBELLES_STATUT.get(p.statut_validation, p.statut_validation),
            'reussi': p.statut_validation == PointageGPS.STATUT_VALIDE,
            'village': p.village_retenu.nom_village if p.village_retenu_id else '',
            'distance_m': round(p.distance_m) if p.distance_m is not None else None,
            'hors_ligne': p.hors_ligne,
        })
    return lignes


JOURNAL_MAX_LIGNES = 500


def employes_du_journal(employe, jour=None):
    """L'employé puis ses subordonnés (directs et indirects) : les personnes dont il peut lire le journal."""
    from apps.employees.models import Employe

    ids = subordonnes_ids(employe, jour)
    return [employe] + list(Employe.objects.filter(id__in=ids).order_by('surnom'))


def journal_pointages(employe, jour_debut, jour_fin, employe_cible_id=None):
    """Journal de pointage (toutes les tentatives, valides ou refusées, manuelles ou automatiques) entre deux jours inclus.

    Périmètre : l'employé et ses subordonnés. `employe_cible_id` restreint à une personne du périmètre
    (None si elle n'en fait pas partie). Récents d'abord, `JOURNAL_MAX_LIGNES` au plus (`tronque=True` au-delà).
    """
    equipe = employes_du_journal(employe, jour_fin)
    noms = {str(e.id): _nom(e) for e in equipe}
    if employe_cible_id:
        if str(employe_cible_id) not in noms:
            return None
        ids = [employe_cible_id]
    else:
        ids = [e.id for e in equipe]
    debut, _ = _bornes_jour(jour_debut)
    _, fin = _bornes_jour(jour_fin)
    qs = (PointageGPS.objects.filter(employe_id__in=ids, timestamp__gte=debut, timestamp__lt=fin)
          .select_related('village_retenu', 'activite__ouvrage').order_by('-timestamp'))
    morceau = list(qs[:JOURNAL_MAX_LIGNES + 1])
    lignes = []
    for p in morceau[:JOURNAL_MAX_LIGNES]:
        local = p.timestamp.astimezone(tz_madagascar)
        creneau = CRENEAU_PAR_TYPE.get(p.type_pointage)
        lignes.append({
            'id': str(p.id),
            'employe_id': str(p.employe_id),
            'employe': noms.get(str(p.employe_id), ''),
            'date': local.date().isoformat(),
            'heure': local.strftime('%H:%M'),
            'type': p.type_pointage,
            'creneau': creneau[4] if creneau else '',
            'statut': p.statut_validation,
            'libelle': LIBELLES_STATUT.get(p.statut_validation, p.statut_validation),
            'reussi': p.statut_validation == PointageGPS.STATUT_VALIDE,
            'village': p.village_retenu.nom_village if p.village_retenu_id else '',
            # Ouvrage prévu à l'activité (refus de distance : « Trop éloigné (Village) · Ouvrage »).
            'ouvrage': (getattr(getattr(p.activite, 'ouvrage', None), 'nom_ouvrage', '') or '') if p.activite_id else '',
            'distance_m': round(p.distance_m) if p.distance_m is not None else None,
            'precision_m': round(p.precision_m) if p.precision_m is not None else None,
            'automatique': p.automatique,
            'hors_ligne': p.hors_ligne,
            'position_simulee': p.position_simulee,
        })
    return {
        'pointages': lignes,
        'tronque': len(morceau) > JOURNAL_MAX_LIGNES,
        'employes': [{'id': str(e.id), 'surnom': _nom(e), 'moi': e.id == employe.id} for e in equipe],
    }
