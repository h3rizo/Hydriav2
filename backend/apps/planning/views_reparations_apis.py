"""
APIs pour le suivi des reparations.

Refonte du planning (lot 3) : plus de lecture ni d'écriture de la table plannings. Les activités
listées (fiches de réparation, ou remarque commençant par « [Saisie depuis la fiche ouvrage] »)
sont réparties dans plusieurs tables métier (reparations, activites_entretien,
activites_rehabilitation, activites_hors_ouvrage, activites_chantier...) :
- filtres, tri et pagination sur le registre commun ActiviteRegistre ;
- puis chargement des objets métier de la page, table par table, sans les colonnes photo(s)
  (jusqu'à 40 Mo par ligne) ;
- écritures sur l'objet métier de la bonne table (services_missions.affecter / enregistrer).
Les contrats JSON sont inchangés (vocabulaire « planning » ; planning_id = id de l'activité).
"""
from datetime import date as date_cls

from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.db.models import ExpressionWrapper, F, IntegerField, Q, Value
from django.db.models.functions import Length, Replace
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, connection, transaction
from apps.planning.services_activites import ChangementDeTableImpossible, deplacer_objet, supprimer as supprimer_activite
import pytz
from decimal import Decimal
from dateutil.relativedelta import relativedelta
import json
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment

from apps.planning.models import PlanningDetail, Activite, BonLivraison, Designation
from apps.planning.models_activites import ActiviteRegistre, TABLE_PAR_CATEGORIE
from apps.planning.models_reparations import HistoriqueReparation
from apps.planning.services_absences import bornes_jour
from apps.planning.services_lecture import MODELES, champ
from apps.planning.views_reparations import (
    _filter_ouvrages_queryset_by_responsable_employe,
    _get_default_repair_organisation_id,
    _get_scoped_modalites_queryset,
    _get_user_scoped_ouvrage_ids,
)
from apps.core.views_mobile_auth import mobile_auth_required
from apps.planning.views import (
    _get_debit_status_label,
    _get_ouvrage_debit_context,
    DebitSourceMesure,
)
from apps.planning.repair_classification import get_reparations_fiches_queryset
from apps.planning.repair_workflow_grading import (
    get_repair_workflow_grading_from_plannings,
)
from apps.employees.models import Employe
from apps.organization.models import Ouvrage
from apps.organization.scoping import get_user_accessible_gestionnaire_ids
from apps.billing.models import PaiementForfaitaire, PointEau, ModaliteGestion
from apps.infrastructure.models import EquipementConstitutif
from apps.geography.models import Commune
from apps.messaging.repair_sync import ensure_repair_conversation, close_repair_conversation
from apps.planning.doublons_reparations import calculer_doublons_securise
from apps.planning.services_missions import (
    PRIORITE_SUIVI_LIBELLES, MissionError, a_cible, affecter, creer_mission_suivante, definir_participants,
    enregistrer, est_reparation_a_phases, est_validee, jour as jour_activite, marquer_mission, parse_date_mg,
    participants as participants_des, priorite_suivi as priorite_suivi_de, resume_reparation, statut_commun,
    suivantes, synchroniser_cloture, table_objet, valeur, valeur_id, verifier_phase,
)
from apps.planning.reparation_composants import (
    ComposantsError, apply_repair_target, composants_disponibles,
    parse_composants_ids, serialize_repair_target, verifier_regles_fiche, regles_fiche,
)

TZ_MG = pytz.timezone('Indian/Antananarivo')
PREFIXE_SAISIE_FICHE_OUVRAGE = '[Saisie depuis la fiche ouvrage]'
MESSAGE_OCCUPATION = (
    "Enregistrement refusé : un employé de cette activité est absent (congé, repos, férié...) "
    "ou déjà occupé ce jour-là. Choisissez une autre date ou un autre employé."
)


# --------------------------------------------------------------------------- #
# Lecture des activités du suivi des réparations (registre + tables métier)
# --------------------------------------------------------------------------- #

def _bornes_annee(annee):
    """[1er janvier, 1er janvier suivant[ en heure de Madagascar (datetimes aware)."""
    return bornes_jour(date_cls(annee, 1, 1))[0], bornes_jour(date_cls(annee + 1, 1, 1))[0]


def _ids_saisie_fiche_ouvrage(ouvrage_ids):
    """Activités saisies depuis la fiche ouvrage (remarque préfixée), toutes tables."""
    ouvrage_ids = list(ouvrage_ids)
    ids = []
    for modele in MODELES.values():
        ids += list(modele.objects.filter(
            ouvrage_id__in=ouvrage_ids, remarque__startswith=PREFIXE_SAISIE_FICHE_OUVRAGE,
        ).values_list('id', flat=True))
    return ids


def _registre_reparations(ouvrage_ids, fiche_poste_ids, avec_saisies_fiche_ouvrage=True):
    """Registre des activités de la page : fiche de réparation OU saisie depuis la fiche ouvrage."""
    ouvrage_ids = list(ouvrage_ids)
    critere = Q(fiche_poste_id__in=list(fiche_poste_ids))
    if avec_saisies_fiche_ouvrage:
        saisies = _ids_saisie_fiche_ouvrage(ouvrage_ids)
        if saisies:
            critere |= Q(id__in=saisies)
    return ActiviteRegistre.objects.filter(ouvrage_id__in=ouvrage_ids).filter(critere)


def _qs_table(table, avec_composants=True):
    """QuerySet d'une table métier avec ses relations, sans photos (OOM gunicorn)."""
    c = lambda nom: champ(table, nom)  # noqa: E731
    relations = ['fiche_poste', 'fiche_poste__type_activites', 'type_activite', c('employe'), 'ouvrage']
    sans = [c('photo'), 'ouvrage__photo']
    if a_cible(table):
        relations += ['phase', c('cible_equipement'), c('cible_equipement') + '__type_equipement',
                      c('cible_point_eau'), c('cible_point_eau') + '__type_point_eau']
        sans += [c('cible_equipement') + '__photos', c('cible_point_eau') + '__photos']
    qs = MODELES[table].objects.select_related(*relations).defer(*sans)
    if a_cible(table) and avec_composants:
        qs = qs.prefetch_related('composants_equipement', 'composants_point_eau')
    return qs


def _par_table(ids):
    """{table: [ids]} d'après le registre."""
    out = {}
    for ident, table in ActiviteRegistre.objects.filter(id__in=list(ids)).values_list('id', 'activite_table'):
        out.setdefault(table, []).append(ident)
    return out


def _charger_activites(ids):
    """{id (str): objet métier} des activités demandées (photos non chargées)."""
    out = {}
    for table, liste in _par_table(ids).items():
        for obj in _qs_table(table).filter(id__in=liste):
            out[str(obj.id)] = obj
    return out


def _activite(planning_id, ouvrage_ids=None):
    """Objet métier d'une activité (dans le périmètre d'ouvrages s'il est donné), ou None."""
    registre = ActiviteRegistre.objects.filter(id=planning_id)
    if ouvrage_ids is not None:
        registre = registre.filter(ouvrage_id__in=list(ouvrage_ids))
    if not registre.exists():
        return None
    return _charger_activites([planning_id]).get(str(planning_id))


def _noms_composants(par_table):
    """{id: {nom de composant}} pour des activités groupées par table (agrégat SQL, sans objets)."""
    out = {}
    for table, ids in par_table.items():
        if not a_cible(table) or not ids:
            continue
        modele = MODELES[table]
        for m2m in ('composants_equipement', 'composants_point_eau'):
            for ident, nom in modele.objects.filter(id__in=ids, **{f'{m2m}__isnull': False}).values_list(
                    'id', f'{m2m}__nom_composant'):
                out.setdefault(ident, set()).add(nom)
    return out


def _photos(activites, compter_seulement):
    """{id: [photos]} (ou {id: nombre} si compter_seulement), lues à part : jamais avec la liste."""
    par_table = {}
    for obj in activites:
        par_table.setdefault(table_objet(obj), []).append(obj.id)
    out = {}
    marqueur = 'data:image/'
    for table, ids in par_table.items():
        col = champ(table, 'photo')
        qs = MODELES[table].objects.filter(id__in=ids)
        if compter_seulement:
            # Nombre d'images calculé par PostgreSQL (occurrences de « data:image/ ») : le JSON
            # des photos n'est pas transféré.
            nombre = ExpressionWrapper(
                (Length(col) - Length(Replace(col, Value(marqueur), Value('')))) / Value(len(marqueur)),
                output_field=IntegerField())
            for ident, nb in qs.annotate(nb_photos=nombre).values_list('id', 'nb_photos'):
                out[ident] = nb or 0
        else:
            for ident, brut in qs.values_list('id', col):
                out[ident] = _parse_planning_photo_payload(brut)
    return out


def _lignes_grading(ouvrage_ids, fiche_poste_ids, annee=None, fiche_poste_id=None, avec_missions=False):
    """Réparations (1res missions) des ouvrages, en dicts pour le grading et les statistiques.

    Clés : id, table, ouvrage_id, fiche_poste_id, date (datetime), estvalide, remarque, fiche_label,
    employe_id, bilan, suite_a_donner."""
    registre = ActiviteRegistre.objects.filter(
        ouvrage_id__in=list(ouvrage_ids), fiche_poste_id__in=list(fiche_poste_ids))
    if fiche_poste_id:
        registre = registre.filter(fiche_poste_id=fiche_poste_id)
    if annee:
        debut, fin = _bornes_annee(annee)
        registre = registre.filter(date_debut__gte=debut, date_debut__lt=fin)
    lignes = {}
    for row in registre.values('id', 'activite_table', 'ouvrage_id', 'fiche_poste_id', 'fiche_poste__tache',
                               'date_debut', 'est_validee', 'employe_id'):
        lignes[row['id']] = {
            'id': row['id'], 'table': row['activite_table'], 'ouvrage_id': row['ouvrage_id'],
            'fiche_poste_id': row['fiche_poste_id'], 'fiche_label': row['fiche_poste__tache'] or '',
            'date': row['date_debut'], 'estvalide': bool(row['est_validee']), 'employe_id': row['employe_id'],
            'remarque': '', 'bilan': '', 'suite_a_donner': '',
        }
    par_table = {}
    for ident, ligne in lignes.items():
        par_table.setdefault(ligne['table'], []).append(ident)
    for table, ids in par_table.items():
        colonnes = ['id', 'remarque', 'bilan', 'suite_a_donner']
        parente = None
        if a_cible(table):
            parente = f"{champ(table, 'activite_parente')}_id"
            colonnes.append(parente)
        for row in MODELES[table].objects.filter(id__in=ids).values(*colonnes):
            if parente and row[parente] and not avec_missions:
                lignes.pop(row['id'], None)  # une réparation = sa 1re mission
                continue
            ligne = lignes[row['id']]
            ligne.update(remarque=row['remarque'] or '', bilan=row['bilan'] or '',
                         suite_a_donner=row['suite_a_donner'] or '')
    return list(lignes.values())


def _est_conflit_occupation(exc):
    cause = getattr(exc, '__cause__', None)
    return (getattr(cause, 'sqlstate', None) or getattr(cause, 'pgcode', None)) == '23P01'


def _reponse_integrite(exc):
    """Erreur JSON claire quand la base refuse une écriture (table occupation : code 23P01)."""
    if _est_conflit_occupation(exc):
        return JsonResponse({'success': False, 'error': MESSAGE_OCCUPATION}, status=409)
    return JsonResponse({'success': False, 'error': f"Enregistrement refusé par la base de données : {exc}"},
                        status=400)


def _table_imposee_par_fiche(obj, fiche):
    """Table imposée par la catégorie de la fiche si elle diffère de celle de l'activité, sinon None."""
    cible = TABLE_PAR_CATEGORIE.get(getattr(fiche, 'categorie_activite', '') or '')
    if cible and cible != table_objet(obj):
        return cible
    return None




def _supprimer_reparation(pid):
    """Supprime une activité et ses lignes liées (détails, bons, pièces, historique).

    SQL direct sur les lignes liées (par activite_id) comme avant la refonte ; l'activité est
    supprimée dans sa table métier (services_activites.supprimer)."""
    pid = str(pid)
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM planningdetails WHERE activite_id = %s", [pid])
        cursor.execute("DELETE FROM bons_livraison WHERE activite_id = %s", [pid])
        cursor.execute("DELETE FROM planning_pieces WHERE activite_id = %s", [pid])
    HistoriqueReparation.objects.filter(reparation_id=pid).delete()
    supprimer_activite(pid)



def _repair_activity_mappings():
    fiches_reparation = list(get_reparations_fiches_queryset())

    fiche_poste_ids = [fiche.id for fiche in fiches_reparation]
    fiche_poste_to_activite_id = {}
    fiche_poste_to_activite_nom = {}

    for fiche in fiches_reparation:
        fiche_id = fiche.id
        type_name = getattr(getattr(fiche, 'type_activites', None), 'nomtype', '') or ''
        fiche_poste_to_activite_id[fiche_id] = fiche_id
        fiche_poste_to_activite_nom[fiche_id] = f"{type_name} {fiche.tache or ''}".strip()

    return (
        [],
        fiche_poste_ids,
        fiche_poste_to_activite_id,
        fiche_poste_to_activite_nom,
        {},
    )


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'vrai', 'yes', 'oui', 'on')
    return False


def _parse_planning_photo_payload(value):
    if not value:
        return []

    if isinstance(value, list):
        items = value
    else:
        try:
            items = json.loads(str(value))
        except (TypeError, ValueError, json.JSONDecodeError):
            return []

    if not isinstance(items, list):
        return []

    normalized = []
    for item in items:
        if not isinstance(item, dict):
            continue
        data_url = str(item.get('data') or '').strip()
        if not data_url.startswith('data:image/'):
            continue
        normalized.append({
            'id': item.get('id'),
            'name': str(item.get('name') or '').strip(),
            'data': data_url,
            'size': item.get('size') or 0,
            'originalSize': item.get('originalSize') or 0,
            'type': str(item.get('type') or '').strip(),
            'date': str(item.get('date') or '').strip(),
        })
    return normalized


def _serialize_planning_photo_payload(value):
    items = _parse_planning_photo_payload(value)
    return json.dumps(items, ensure_ascii=True) if items else ''


def _request_actor(request):
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "employe", None)


def _normalize_participant_ids(values):
    if values is None:
        return []
    if isinstance(values, str):
        raw_values = values.split(',')
    else:
        raw_values = values

    participant_ids = []
    seen = set()
    for value in raw_values:
        candidate = str(value or '').strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        participant_ids.append(candidate)
    return participant_ids


def _get_selected_organisation_id(request, gestionnaire_ids):
    selected = (request.GET.get('organisation') or '').strip()
    if selected and selected.lower() == 'all':
        selected = ''
    if selected:
        return selected

    return _get_default_repair_organisation_id(request.user, gestionnaire_ids)


def _get_scoped_ouvrage_ids_for_request(request):
    gestionnaire_ids = get_user_accessible_gestionnaire_ids(request.user)
    organisation_id = _get_selected_organisation_id(request, gestionnaire_ids)

    annee_filter = (request.GET.get('annee') or '').strip()
    try:
        annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
    except (TypeError, ValueError):
        annee_int = None

    ouvrage_ids = _get_user_scoped_ouvrage_ids(
        organisation_id,
        gestionnaire_ids,
        request.user,
        annee=annee_int,
    )
    return organisation_id, ouvrage_ids



@csrf_exempt
@require_http_methods(["POST"])
def api_supprimer_reparation(request, planning_id):
    """API pour supprimer une reparation (activité de sa table métier) et ses lignes liées."""

    try:
        obj = _activite(planning_id)
        if obj is None:
            return JsonResponse({
                'success': False,
                'error': 'Reparation non trouvee'
            }, status=404)

        # Sauvegarder les infos pour le message
        description = obj.fiche_poste.tache if obj.fiche_poste else "Reparation"
        close_repair_conversation(
            obj,
            actor=_request_actor(request),
            reason="Reparation supprimee. Discussion archivee automatiquement.",
            notify_completion=False,
        )

        with transaction.atomic():
            _supprimer_reparation(obj.id)

        return JsonResponse({
            'success': True,
            'message': f'{description} supprimee avec succes'
        })

    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



def _point_eau_label(point_eau):
    """
    « [Type][IDXLS] - Nom d'abonné », le type étant collé à l'IDXLS (ex. « BP12 - RAKOTO Jean »).
    Repli sur le code du point d'eau sans nom d'abonné ; sans IDXLS, le type précède le nom.
    """
    nom = point_eau.nomabonne or point_eau.code_point_eau
    idxls = str(point_eau.idxls).strip() if getattr(point_eau, 'idxls', None) else ''
    type_obj = getattr(point_eau, 'type_point_eau', None)
    type_nom = (getattr(type_obj, 'nom_type', '') or '').strip()
    reference = f"{type_nom}{idxls}"
    if reference and nom:
        return f"{reference} - {nom}"
    return nom or reference or None



def _cible_affichage(planning, repli):
    """Nom et type de la cible d'une réparation : cible enregistrée, sinon déduite des détails/bons."""
    if valeur_id(planning, 'cible_equipement'):
        return {'cible_type': 'equipement', 'cible_nom': valeur(planning, 'cible_equipement').nom}
    if valeur_id(planning, 'cible_point_eau'):
        return {'cible_type': 'point_eau', 'cible_nom': _point_eau_label(valeur(planning, 'cible_point_eau'))}
    if repli:
        noms = list(repli['equipements'].values()) + list(repli['points_eau'].values())
        noms = [n for n in noms if n]
        if noms:
            return {
                'cible_type': 'equipement' if repli['equipements'] else 'point_eau',
                'cible_nom': ' · '.join(dict.fromkeys(noms)),
            }
    return {'cible_type': None, 'cible_nom': None}



def _recurrence_composant(entry, tz_madagascar, today):
    """Compteur de récurrence (même ouvrage, même composant) pour l'affichage."""
    if not entry:
        return {'recurrence_count': 0, 'recurrence_derniere_date': None, 'recurrence_recente': False}
    derniere_date = entry['derniere_date']
    derniere_date_str = None
    recente = False
    if derniere_date:
        date_aware = derniere_date if derniere_date.tzinfo else timezone.make_aware(derniere_date)
        derniere_date_locale = date_aware.astimezone(tz_madagascar).date()
        derniere_date_str = derniere_date_locale.strftime('%Y-%m-%d')
        recente = derniere_date_locale >= (today - relativedelta(months=3))
    return {
        'recurrence_count': entry['count'],
        'recurrence_derniere_date': derniere_date_str,
        'recurrence_recente': recente,
    }



@mobile_auth_required
@require_http_methods(["GET"])
def api_reparations_list(request):
    """API pour lister les reparations avec filtres"""

    try:
        # Recuperer les filtres
        planning_id = request.GET.get('planning_id')
        ouvrage_id = request.GET.get('ouvrage_id')
        activite_id = (request.GET.get('activite_id') or request.GET.get('activite') or '').strip()
        annee_filter = request.GET.get('annee', 'all')
        limit_raw = request.GET.get('limit')
        offset_raw = request.GET.get('offset')
        summary_only = _as_bool(request.GET.get('summary') or request.GET.get('summary_only'))
        try:
            annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
        except (TypeError, ValueError):
            annee_int = None
        try:
            limit = int(limit_raw) if limit_raw else 100
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 1000))
        try:
            offset = max(0, int(offset_raw)) if offset_raw else 0
        except (TypeError, ValueError):
            offset = 0

        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({
                'success': True,
                'reparations': [],
                'total': 0
            })

        # Recuperer les activites de reparation/rehabilitation
        repair_activities, fiche_poste_ids, fiche_poste_to_activite_id, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()

        # Filtres, tri et pagination sur le registre des activités (toutes tables métier)
        registre = _registre_reparations(scoped_ouvrage_ids, fiche_poste_ids)
        if planning_id:
            registre = registre.filter(id=planning_id)
        # Filtre par ouvrage
        if ouvrage_id:
            registre = registre.filter(ouvrage_id=ouvrage_id)
        if activite_id and activite_id != 'all':
            registre = registre.filter(fiche_poste_id=activite_id)
        if annee_int:
            debut_annee, fin_annee = _bornes_annee(annee_int)
            registre = registre.filter(date_debut__gte=debut_annee, date_debut__lt=fin_annee)
        registre = registre.order_by(F('date_debut').desc(nulls_first=True), 'id')

        # Construire la reponse
        data = []
        tz_madagascar = TZ_MG
        today = timezone.now().astimezone(tz_madagascar).date()

        total_disponible = registre.count()
        page_ids = list(registre.values_list('id', flat=True)[offset:offset + limit])
        objets = _charger_activites(page_ids)
        plannings_page = [objets[str(i)] for i in page_ids if str(i) in objets]
        doublons_par_planning = calculer_doublons_securise([p.id for p in plannings_page])

        # Récurrence : combien de fois ce composant a déjà été traité sur ce même ouvrage,
        # toutes activités de réparation confondues (utile pour repérer un composant qui
        # casse souvent). Cherché sur l'historique complet des ouvrages présents dans la page.
        recurrence_par_planning = {}
        ouvrage_ids_page = {p.ouvrage_id for p in plannings_page if p.ouvrage_id}
        if ouvrage_ids_page:
            historique = list(_registre_reparations(ouvrage_ids_page, fiche_poste_ids).values_list(
                'id', 'activite_table', 'ouvrage_id', 'date_debut'))
            historique_par_table = {}
            for hid, table, _, _ in historique:
                historique_par_table.setdefault(table, []).append(hid)
            noms_par_activite = _noms_composants(historique_par_table)
            # index[(ouvrage_id, nom_composant)] = liste de (activite_id, date)
            occurrences_index = {}
            for hid, _, h_ouvrage_id, h_date in historique:
                for nom in noms_par_activite.get(hid, ()):
                    occurrences_index.setdefault((h_ouvrage_id, nom), []).append((hid, h_date))

            for planning in plannings_page:
                if not planning.ouvrage_id or not a_cible(table_objet(planning)):
                    continue
                noms_ligne = {c.nom_composant for c in planning.composants_equipement.all()} \
                    | {c.nom_composant for c in planning.composants_point_eau.all()}
                meilleur_count, meilleure_date = 0, None
                for nom in noms_ligne:
                    autres = [
                        (pid, d) for pid, d in occurrences_index.get((planning.ouvrage_id, nom), [])
                        if pid != planning.id
                    ]
                    dates = [d for _, d in autres if d]
                    plus_recente = max(dates) if dates else None
                    if len(autres) > meilleur_count or (len(autres) == meilleur_count and autres and plus_recente and (
                            meilleure_date is None or plus_recente > meilleure_date)):
                        meilleur_count = len(autres)
                        meilleure_date = plus_recente
                if meilleur_count:
                    recurrence_par_planning[planning.id] = {
                        'count': meilleur_count,
                        'derniere_date': meilleure_date,
                    }

        # Cible de repli (comme dans le formulaire « Modifier ») : quand la réparation n'a pas de
        # cible enregistrée, on la déduit de ses détails puis de ses bons de livraison.
        # Deux requêtes groupées, valables aussi en mode résumé (sans détails chargés).
        cibles_repli = {}

        # Réparations en plusieurs missions : phases par activité et missions suivantes des racines.
        from apps.planning.models_phases import PhaseActivite
        from apps.planning.services_missions import mission_dict, mission_faite
        fiches_a_phases = set(PhaseActivite.objects.filter(
            fiche_poste_id__in={p.fiche_poste_id for p in plannings_page if p.fiche_poste_id}
        ).values_list('fiche_poste_id', flat=True))
        suivantes_par_racine = {}
        racines_par_table = {}
        for p in plannings_page:
            table = table_objet(p)
            if a_cible(table) and not valeur_id(p, 'activite_parente'):
                racines_par_table.setdefault(table, []).append(p.id)
        for table, racine_ids in racines_par_table.items():
            parente = f"{champ(table, 'activite_parente')}_id"
            for m in (MODELES[table].objects.filter(**{f'{parente}__in': racine_ids})
                      .select_related('phase', champ(table, 'employe')).defer(champ(table, 'photo'))
                      .order_by(champ(table, 'date_debut'), 'created_at')):
                suivantes_par_racine.setdefault(getattr(m, parente), []).append(m)

        def _infos_missions(planning):
            suivantes_ = suivantes_par_racine.get(planning.id, [])
            phase_id = getattr(planning, 'phase_id', None)
            parente_id = valeur_id(planning, 'activite_parente')
            a_phases = bool(phase_id or suivantes_)
            infos = {
                'reparation_parente_id': str(parente_id) if parente_id else None,
                'phase_id': str(phase_id) if phase_id else None,
                'phase_nom': planning.phase.nom if phase_id else None,
                'phase_finale': bool(phase_id and planning.phase.est_finale),
                'activite_a_phases': planning.fiche_poste_id in fiches_a_phases,
                'reparation_a_phases': a_phases,
                'mission_faite': mission_faite(planning) if a_cible(table_objet(planning)) else est_validee(planning),
                'missions': [],
            }
            if not parente_id and a_phases:
                infos['missions'] = [mission_dict(m) for m in [planning] + suivantes_]
            return infos

        def _ajouter_cible_repli(planning_id, equipement, point_eau):
            entry = cibles_repli.setdefault(str(planning_id), {'equipements': {}, 'points_eau': {}})
            if equipement is not None:
                entry['equipements'].setdefault(str(equipement.id), equipement.nom)
            if point_eau is not None:
                entry['points_eau'].setdefault(str(point_eau.id), _point_eau_label(point_eau))

        sans_cible_ids = [p.id for p in plannings_page
                          if not valeur_id(p, 'cible_equipement') and not valeur_id(p, 'cible_point_eau')]
        if sans_cible_ids:
            for d in PlanningDetail.objects.filter(activite_id__in=sans_cible_ids).select_related(
                    'equipement_constitutif', 'point_eau', 'point_eau__type_point_eau').defer(
                    'equipement_constitutif__photos', 'point_eau__photos'):
                _ajouter_cible_repli(d.activite_id, d.equipement_constitutif, d.point_eau)
            for b in BonLivraison.objects.filter(activite_id__in=sans_cible_ids).select_related(
                    'equipement', 'point_eau', 'point_eau__type_point_eau').defer(
                    'equipement__photos', 'point_eau__photos'):
                _ajouter_cible_repli(b.activite_id, b.equipement, b.point_eau)

        page_activite_ids = [p.id for p in plannings_page]
        participants_par_activite = participants_des(page_activite_ids)
        photos_par_activite = _photos(plannings_page, compter_seulement=summary_only)

        details_par_activite = {}
        bons_par_activite = {}
        if not summary_only and page_activite_ids:
            for detail in PlanningDetail.objects.filter(activite_id__in=page_activite_ids).select_related(
                    'designation',
                    'designation__type_designation',
                    'equipement_constitutif',
                    'point_eau'
            ).defer('equipement_constitutif__photos', 'point_eau__photos'):
                details_par_activite.setdefault(detail.activite_id, []).append(detail)
            try:
                for bon in BonLivraison.objects.filter(activite_id__in=page_activite_ids).select_related(
                        'designation',
                        'equipement',
                        'point_eau',
                ).defer('equipement__photos', 'point_eau__photos').order_by('-created_at'):
                    bons_par_activite.setdefault(bon.activite_id, []).append(bon)
            except Exception:
                bons_par_activite = {}

        for planning in plannings_page:
            if not est_validee(planning) and not valeur_id(planning, 'activite_parente'):
                ensure_repair_conversation(planning, actor=_request_actor(request), notify=False)

            # Date en timezone Madagascar
            date_prevue_str = None
            date_locale = jour_activite(planning)
            if date_locale:
                date_prevue_str = date_locale.strftime('%Y-%m-%d')

            # Determiner le statut en fonction de la validation ET de la date
            if est_validee(planning):
                statut_val = 'validee'
                statut_display = 'Validée'
            else:
                # Si la date est dans le futur: planifiée
                # Si la date est passée ou aujourd'hui: en cours
                if date_locale and date_locale > today:
                    statut_val = 'planifiee'
                    statut_display = 'Planifiée'
                else:
                    statut_val = 'en_cours'
                    statut_display = 'En cours'
                if (not valeur_id(planning, 'activite_parente') and getattr(planning, 'phase_id', None)
                        and statut_commun(planning) == 'termine'):
                    statut_display = 'Phase faite : mission suivante à prévoir'

            if summary_only:
                planning_photos = []
                photo_count = photos_par_activite.get(planning.id, 0)
            else:
                planning_photos = photos_par_activite.get(planning.id, [])
                photo_count = len(planning_photos)

            details = []
            if not summary_only:
                for detail in details_par_activite.get(planning.id, []):
                    # Construire les infos du detail
                    detail_info = {
                        'id': str(detail.id),
                        'designation': detail.designation.nom if detail.designation else 'Sans désignation',
                        'designation_id': str(detail.designation.id) if detail.designation else None,
                        'type_designation': detail.designation.type_designation.nom if detail.designation and detail.designation.type_designation else None,
                        'quantite': detail.quantity or 0,  # Corrigé: quantity au lieu de quantite
                        'prix_unitaire': float(detail.pu) if detail.pu else 0.0,
                        'montant': float(detail.montant) if detail.montant else 0.0,
                        'equipement': detail.equipement_constitutif.nom if detail.equipement_constitutif else None,
                        'equipement_id': str(detail.equipement_constitutif.id) if detail.equipement_constitutif else None,
                        'point_eau': detail.point_eau.nomabonne or detail.point_eau.code_point_eau if detail.point_eau else None,
                        'point_eau_id': str(detail.point_eau.id) if detail.point_eau else None,
                        'retour_caissiere': detail.retour,  # Corrigé: retour au lieu de retour_caissiere
                        'date_retour': detail.date_retour.strftime('%Y-%m-%d') if detail.date_retour else None,
                    }
                    details.append(detail_info)

            bons_livraison = []
            if not summary_only:
                try:
                    for bon in bons_par_activite.get(planning.id, []):
                        if bon.retour:
                            bon_statut = 'retour'
                        elif bon.utilise:
                            bon_statut = 'livre'
                        else:
                            bon_statut = 'en_cours'

                        magasin_display = bon.magasin or ''
                        try:
                            from apps.planning.views_livraisons import _resolve_magasin_from_magasin_text
                            magasin_obj = _resolve_magasin_from_magasin_text(bon.magasin)
                            if magasin_obj:
                                magasin_display = magasin_obj.nom_magasin or ''
                                if getattr(magasin_obj, 'base', None) and magasin_obj.base.nom_base:
                                    magasin_display = f"{magasin_display} ({magasin_obj.base.nom_base})"
                        except Exception:
                            pass

                        bons_livraison.append({
                            'id': str(bon.id),
                            'designation': bon.designation.nom if bon.designation else None,
                            'designation_id': str(bon.designation.id) if bon.designation else None,
                            'quantite': bon.quantite or 0,
                            'magasin': bon.magasin or '',
                            'magasin_display': magasin_display,
                            'equipement': bon.equipement.nom if bon.equipement else None,
                            'equipement_id': str(bon.equipement.id) if bon.equipement else None,
                            'point_eau': bon.point_eau.nomabonne or bon.point_eau.code_point_eau if bon.point_eau else None,
                            'point_eau_id': str(bon.point_eau.id) if bon.point_eau else None,
                            'numero_bon': bon.numero_bon or '',
                            'utilise': bool(bon.utilise),
                            'statut': bon_statut,
                        })
                except Exception:
                    pass

            titulaire = valeur(planning, 'employe')
            priorite = priorite_suivi_de(planning)
            cible_point_eau_id = valeur_id(planning, 'cible_point_eau')
            cible_equipement_id = valeur_id(planning, 'cible_equipement')
            data.append({
                'id': str(planning.id),
                'description': planning.fiche_poste.tache if planning.fiche_poste else 'Reparation',
                'activite_nom': planning.fiche_poste.tache if planning.fiche_poste else None,
                'activite_id': str(planning.fiche_poste_id) if planning.fiche_poste_id else None,
                'fiche_poste_nom': planning.fiche_poste.tache if planning.fiche_poste else None,
                'fiche_poste_id': str(planning.fiche_poste_id) if planning.fiche_poste_id else None,
                'type_activite_nom': getattr(getattr(planning.fiche_poste, 'type_activites', None), 'nomtype', None),
                'remarque': planning.remarque or '',
                'bilan': planning.bilan or '',
                'suite_a_donner': planning.suite_a_donner or '',
                'priorite_suivi': priorite or '',
                'priorite_suivi_display': PRIORITE_SUIVI_LIBELLES.get(priorite, priorite or '') if priorite else '',
                'statut': statut_val,
                'statut_display': statut_display,
                'date_prevue': date_prevue_str,
                'assigne_a': {
                    'id': str(titulaire.id),
                    'surnom': titulaire.surnom
                } if titulaire else None,
                'participants': [
                    {
                        'id': str(participant.id),
                        'surnom': participant.surnom,
                    }
                    for participant in participants_par_activite.get(planning.id, [])
                ],
                'ouvrage_id': str(planning.ouvrage.id) if planning.ouvrage else None,
                'ouvrage_nom': planning.ouvrage.nom_ouvrage if planning.ouvrage else 'Sans ouvrage',
                'point_eau_id': (str(cible_point_eau_id) if cible_point_eau_id else None)
                    or next((d.get('point_eau_id') for d in details if d.get('point_eau_id')), None)
                    or next((b.get('point_eau_id') for b in bons_livraison if b.get('point_eau_id')), None),
                'equipement_id': (str(cible_equipement_id) if cible_equipement_id else None)
                    or next((d.get('equipement_id') for d in details if d.get('equipement_id')), None)
                    or next((b.get('equipement_id') for b in bons_livraison if b.get('equipement_id')), None),
                **serialize_repair_target(planning),
                **_cible_affichage(planning, cibles_repli.get(str(planning.id))),
                **_recurrence_composant(recurrence_par_planning.get(planning.id), tz_madagascar, today),
                **_infos_missions(planning),
                'doublons': doublons_par_planning.get(str(planning.id)),
                'summary_only': bool(summary_only),
                'photos': [] if summary_only else planning_photos,
                'photo_count': photo_count,
                'details': details,
                'bons_livraison': bons_livraison,
                'total_details': len(details),
                'total_bons_livraison': len(bons_livraison),
            })

        return JsonResponse({
            'success': True,
            'reparations': data,
            'total': total_disponible,
            'offset': offset,
            'limit': limit,
            'has_more': offset + len(data) < total_disponible,
        })

    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_modifier_reparation(request, planning_id):
    """API pour modifier l'activité, l'employé, la date et la remarque d'une réparation"""
    try:
        import json
        from datetime import datetime
        data = json.loads(request.body)

        planning = _activite(planning_id)
        if planning is None:
            return JsonResponse({
                'success': False,
                'error': 'Planning introuvable'
            }, status=404)
        fiche_avant = planning.fiche_poste_id
        changements = {}

        # Récupérer les données
        activite_id = data.get('activite_id')
        fiche_poste_id = data.get('fiche_poste_id')
        employe_id = data.get('employe_id')
        date_prevue_str = data.get('date_prevue')
        remarque = data.get('remarque', '')
        detail_payload = data.get('detail') or {}
        details_payload = data.get('details')
        bons_payload = data.get('bons_livraison')
        repair_point_eau_id = (data.get('point_eau_id') or '').strip()
        repair_equipement_id = (data.get('equipement_id') or '').strip()
        has_photos_payload = ('photos' in data) or ('photo' in data)
        photos_payload = data.get('photos', data.get('photo'))
        participant_ids = _normalize_participant_ids(
            data.get('participants')
            or data.get('participants_ids')
            or data.get('participants[]')
        )
        suite_a_donner = data.get('suite_a_donner', data.get('suiteadonner', ''))
        priorite_suivi = (data.get('priorite_suivi') or '').strip().lower() or None
        has_validation_flag = ('validation' in data) or ('estvalide' in data)
        validation_requested = _as_bool(data.get('validation') or data.get('estvalide'))

        valid_priorites = {'basse', 'normale', 'haute', 'critique'}
        if priorite_suivi and priorite_suivi not in valid_priorites:
            return JsonResponse({
                'success': False,
                'error': 'Priorité invalide'
            }, status=400)
        if repair_point_eau_id and repair_equipement_id:
            return JsonResponse({
                'success': False,
                'error': "La réparation ne peut pas cibler à la fois un point d'eau et un équipement"
            }, status=400)

        repair_point_eau = None
        repair_equipement = None
        if repair_point_eau_id:
            try:
                repair_point_eau = PointEau.objects.defer('photos').get(id=repair_point_eau_id)
            except PointEau.DoesNotExist:
                return JsonResponse({
                    'success': False,
                    'error': "Point d'eau introuvable"
                }, status=404)
        if repair_equipement_id:
            try:
                repair_equipement = EquipementConstitutif.objects.defer('photos').get(id=repair_equipement_id)
            except EquipementConstitutif.DoesNotExist:
                return JsonResponse({
                    'success': False,
                    'error': 'Equipement introuvable'
                }, status=404)

        # Valider la fiche de poste ou l'ancien activite_id de compatibilite
        fiche_cible = planning.fiche_poste
        if fiche_poste_id:
            from apps.employees.models import FichePoste
            try:
                fiche_poste = FichePoste.objects.select_related('type_activites').get(id=fiche_poste_id)
            except FichePoste.DoesNotExist:
                return JsonResponse({
                    'success': False,
                    'error': 'Fiche de poste introuvable'
                }, status=404)

            fiche_cible = fiche_poste
            changements.update(fiche_poste=fiche_poste, type_activite=fiche_poste.type_activites)
        elif activite_id:
            from apps.employees.models import FichePoste
            try:
                fiche_poste = FichePoste.objects.select_related('type_activites').get(id=activite_id)
                fiche_cible = fiche_poste
                changements.update(fiche_poste=fiche_poste, type_activite=fiche_poste.type_activites)
            except FichePoste.DoesNotExist:
                try:
                    activite = Activite.objects.select_related('type_activite').get(id=activite_id)
                    changements['type_activite'] = activite.type_activite
                except Activite.DoesNotExist:
                    return JsonResponse({
                        'success': False,
                        'error': 'Fiche de poste ou activite introuvable'
                    }, status=404)

                _, _, _, _, activite_to_fiche_poste_id = _repair_activity_mappings()
                fiche_poste_id = (
                    activite_to_fiche_poste_id.get(activite.id)
                    or activite_to_fiche_poste_id.get(str(activite.id))
                )
                if fiche_poste_id:
                    try:
                        fiche_poste = FichePoste.objects.get(id=fiche_poste_id)
                        fiche_cible = fiche_poste
                        changements['fiche_poste'] = fiche_poste
                    except FichePoste.DoesNotExist:
                        pass

        fiche_change = getattr(fiche_cible, 'id', None) != fiche_avant
        table_a_deplacer = None
        if fiche_change and fiche_cible is not None:
            # La nouvelle fiche relève d'une autre table : l'activité y est déplacée (même UUID), comme
            # le faisait l'aiguillage avant la refonte.
            table_a_deplacer = _table_imposee_par_fiche(planning, fiche_cible)

        # Valider et mettre à  jour l'employé
        if employe_id:
            try:
                employe = Employe.objects.get(id=employe_id)
                changements['employe'] = employe
            except Employe.DoesNotExist:
                return JsonResponse({
                    'success': False,
                    'error': 'Employé introuvable'
                }, status=404)

        # Valider et mettre à  jour la date (journée Madagascar)
        if date_prevue_str:
            try:
                changements['jour'] = datetime.strptime(date_prevue_str, '%Y-%m-%d').date()
            except ValueError:
                return JsonResponse({
                    'success': False,
                    'error': 'Format de date invalide (YYYY-MM-DD attendu)'
                }, status=400)

        # Règles de l'activité (cible / composants obligatoires ou restreints), avant toute écriture
        if 'point_eau_id' in data or 'equipement_id' in data:
            composants_recus = parse_composants_ids(data)
            if composants_recus is None:
                cible_identique = (
                    (valeur_id(planning, 'cible_equipement') or None) == (repair_equipement.id if repair_equipement else None)
                    and (valeur_id(planning, 'cible_point_eau') or None) == (repair_point_eau.id if repair_point_eau else None)
                )
                composants_recus = (
                    [str(c.id) for c in planning.composants_equipement.all()]
                    + [str(c.id) for c in planning.composants_point_eau.all()]
                ) if cible_identique and a_cible(table_objet(planning)) else []
            try:
                verifier_regles_fiche(fiche_cible, repair_equipement, repair_point_eau, composants_recus)
            except ComposantsError as exc:
                return JsonResponse({'success': False, 'error': str(exc)}, status=400)

        changements['remarque'] = remarque
        changements['suite_a_donner'] = suite_a_donner or ''
        changements['priorite_suivi'] = priorite_suivi
        if has_photos_payload:
            changements['photo'] = _serialize_planning_photo_payload(photos_payload)
        if has_validation_flag:
            changements['est_validee'] = validation_requested
            changements['statut'] = 'termine' if validation_requested else 'en_cours'
        avec_missions = a_cible(table_objet(planning))
        if fiche_change:
            if avec_missions and (valeur_id(planning, 'activite_parente') or suivantes(planning).exists()):
                return JsonResponse({'success': False, 'error':
                                     "Réparation en plusieurs missions : l'activité ne peut pas être changée"}, status=400)
            if getattr(planning, 'phase_id', None) and 'phase_id' not in data:
                changements['phase'] = None  # la phase appartenait à l'ancienne activité
        if 'phase_id' in data and avec_missions:
            try:
                changements['phase'] = verifier_phase(getattr(fiche_cible, 'id', None),
                                                      (data.get('phase_id') or '').strip() or None)
            except MissionError as exc:
                return JsonResponse({'success': False, 'error': str(exc)}, status=400)

        actor = _request_actor(request)
        with transaction.atomic():
            if table_a_deplacer:
                try:
                    planning = deplacer_objet(planning, table_a_deplacer)
                except ChangementDeTableImpossible as exc:
                    return JsonResponse({'success': False, 'error': str(exc)}, status=400)
            enregistrer(planning, affecter(planning, **changements))
            if has_validation_flag or 'phase_id' in data:
                synchroniser_cloture(planning, actor=actor)
                planning.refresh_from_db(fields=['est_validee'])

            if 'point_eau_id' in data or 'equipement_id' in data:
                try:
                    apply_repair_target(
                        planning, repair_equipement, repair_point_eau, parse_composants_ids(data)
                    )
                except ComposantsError as exc:
                    transaction.set_rollback(True)
                    return JsonResponse({'success': False, 'error': str(exc)}, status=400)

            secondary_participant_ids = []
            owner_id = str(valeur_id(planning, 'employe') or '').strip()
            seen_participants = set()
            for participant_id in participant_ids:
                participant_str = str(participant_id or '').strip()
                if not participant_str or participant_str == owner_id or participant_str in seen_participants:
                    continue
                seen_participants.add(participant_str)
                secondary_participant_ids.append(participant_str)
            definir_participants(planning, secondary_participant_ids)

            details_explicit = isinstance(details_payload, list)
            if details_explicit:
                detail_rows = details_payload
            elif detail_payload:
                detail_rows = [detail_payload]
            else:
                detail_rows = []

            has_material_rows = False
            has_bon_rows = False
            if detail_rows or details_explicit:
                existing_details = {
                    str(d.id): d for d in PlanningDetail.objects.filter(activite_id=planning.id)
                }
                seen_detail_ids = set()

                for row in detail_rows:
                    designation_id = row.get('designation_id')
                    if not designation_id:
                        continue

                    try:
                        designation = Designation.objects.get(id=designation_id)
                    except Designation.DoesNotExist:
                        transaction.set_rollback(True)
                        return JsonResponse({
                            'success': False,
                            'error': 'Designation detail introuvable'
                        }, status=404)

                    try:
                        quantity = float(row.get('quantity') or 1)
                    except (TypeError, ValueError):
                        quantity = 1

                    try:
                        pu = Decimal(str(designation.prix_unitaire or 0))
                    except Exception:
                        pu = Decimal('0')

                    detail_id = str(row.get('detail_id') or '').strip()

                    detail = existing_details.get(detail_id) if detail_id else None
                    if detail:
                        detail.designation = designation
                        detail.quantity = quantity
                        detail.pu = pu
                        detail.equipement_constitutif = repair_equipement
                        detail.point_eau = repair_point_eau
                        detail.save()
                        seen_detail_ids.add(str(detail.id))
                    else:
                        detail = PlanningDetail.objects.create(
                            activite_id=planning.id,
                            designation=designation,
                            quantity=quantity,
                            pu=pu,
                            montant=Decimal('0'),
                            equipement_constitutif=repair_equipement,
                            point_eau=repair_point_eau,
                        )
                        seen_detail_ids.add(str(detail.id))
                        has_material_rows = True

                    if detail.designation_id:
                        has_material_rows = True

                # Supprimer les details retires dans le modal
                for current_id, current_detail in existing_details.items():
                    if current_id not in seen_detail_ids:
                        current_detail.delete()

            if isinstance(bons_payload, list):
                has_bon_rows = bool(bons_payload)
                existing_bons = {
                    str(b.id): b for b in BonLivraison.objects.filter(activite_id=planning.id)
                }
                seen_bon_ids = set()

                for row in bons_payload:
                    designation_id = row.get('designation_id')
                    if not designation_id:
                        continue

                    try:
                        designation = Designation.objects.get(id=designation_id)
                    except Designation.DoesNotExist:
                        transaction.set_rollback(True)
                        return JsonResponse({
                            'success': False,
                            'error': 'Designation bon de livraison introuvable'
                        }, status=404)

                    try:
                        quantite = float(row.get('quantite') or row.get('quantity') or 1)
                    except (TypeError, ValueError):
                        quantite = 1
                    magasin = (row.get('magasin') or '').strip() or None
                    bon_id = str(row.get('bon_id') or row.get('id') or '').strip()
                    bon = existing_bons.get(bon_id) if bon_id else None
                    if bon:
                        bon.designation = designation
                        bon.quantite = quantite
                        bon.magasin = magasin
                        bon.equipement = repair_equipement
                        bon.point_eau = repair_point_eau
                        bon.save()
                        seen_bon_ids.add(str(bon.id))
                    else:
                        bon = BonLivraison.objects.create(
                            activite_id=planning.id,
                            designation=designation,
                            quantite=quantite,
                            magasin=magasin,
                            equipement=repair_equipement,
                            point_eau=repair_point_eau,
                        )
                        seen_bon_ids.add(str(bon.id))

                for current_id, current_bon in existing_bons.items():
                    if current_id not in seen_bon_ids:
                        current_bon.delete()

        # Conversation de suivi : après l'écriture (la messagerie ne doit pas annuler la modification)
        if est_validee(planning):
            close_repair_conversation(
                planning,
                actor=actor,
                reason="Reparation terminee depuis le suivi reparations.",
            )
        else:
            ensure_repair_conversation(planning, actor=actor, notify=True)

        return JsonResponse({
            'success': True,
            'message': 'Réparation modifiée avec succès'
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



BULK_UPDATE_MAX = 500


def _peut_supprimer_reparations(user):
    from apps.employees.permissions import is_directeur_poste
    return bool(getattr(user, 'is_superuser', False) or is_directeur_poste(user))



@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_reparations_bulk_delete(request):
    """
    Suppression (définitive) de réparations depuis la vue consolidée.
    Réservée au directeur (ou superuser) ; limitée au périmètre de l'utilisateur.
    Corps : {"ids": [...]}
    """
    if not _peut_supprimer_reparations(request.user):
        return JsonResponse(
            {'success': False, 'error': 'Suppression réservée au directeur'}, status=403)

    try:
        payload = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': 'Corps JSON invalide'}, status=400)
    ids = payload.get('ids') if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids:
        return JsonResponse({'success': False, 'error': 'ids est requis'}, status=400)
    ids = list(dict.fromkeys(str(i) for i in ids))
    if len(ids) > BULK_UPDATE_MAX:
        return JsonResponse(
            {'success': False, 'error': f'Maximum {BULK_UPDATE_MAX} réparations par opération'}, status=400)

    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        _, fiche_poste_ids, _, _, _ = _repair_activity_mappings()
        try:
            retenus = list(_registre_reparations(scoped_ouvrage_ids, fiche_poste_ids)
                           .filter(id__in=ids).values_list('id', flat=True))
        except (DjangoValidationError, ValueError):
            return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)
        plannings = list(_charger_activites(retenus).values())

        actor = _request_actor(request)
        for planning in plannings:
            close_repair_conversation(
                planning, actor=actor,
                reason="Reparation supprimee. Discussion archivee automatiquement.",
                notify_completion=False,
            )

        # Même suppression que api_supprimer_reparation (lignes liées puis activité métier)
        deleted_ids = []
        with transaction.atomic():
            for planning in plannings:
                pid = str(planning.id)
                _supprimer_reparation(pid)
                deleted_ids.append(pid)

        return JsonResponse({
            'success': True,
            'deleted': len(deleted_ids),
            'deleted_ids': deleted_ids,
            'ignored': [i for i in ids if i not in set(deleted_ids)],
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)


@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_reparations_bulk_update(request):
    """
    Mise à jour groupée (vue consolidée) : date, activité (fiche de poste) et/ou validation.

    Corps : {"ids": [...], "changes": {"date_prevue": "YYYY-MM-DD", "fiche_poste_id": "...", "estvalide": bool}}
    Seuls les champs présents dans "changes" sont modifiés ; remarque, participants, détails
    et cible ne sont pas touchés.
    """
    from datetime import datetime

    try:
        payload = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': 'Corps JSON invalide'}, status=400)

    ids = payload.get('ids') if isinstance(payload, dict) else None
    changes = payload.get('changes') if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids or not isinstance(changes, dict):
        return JsonResponse({'success': False, 'error': 'ids et changes sont requis'}, status=400)
    ids = list(dict.fromkeys(str(i) for i in ids))
    if len(ids) > BULK_UPDATE_MAX:
        return JsonResponse(
            {'success': False, 'error': f'Maximum {BULK_UPDATE_MAX} réparations par opération'}, status=400)

    new_jour = None
    if changes.get('date_prevue'):
        try:
            new_jour = datetime.strptime(str(changes['date_prevue']), '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse(
                {'success': False, 'error': 'Format de date invalide (YYYY-MM-DD attendu)'}, status=400)

    new_fiche = None
    if changes.get('fiche_poste_id'):
        new_fiche = get_reparations_fiches_queryset().select_related('type_activites').filter(
            id=changes['fiche_poste_id']).first()
        if not new_fiche:
            return JsonResponse(
                {'success': False, 'error': "Activité introuvable parmi les activités de réparation"}, status=400)

    has_validation = 'estvalide' in changes
    validation = _as_bool(changes.get('estvalide')) if has_validation else None

    if new_jour is None and new_fiche is None and not has_validation:
        return JsonResponse({'success': False, 'error': 'Aucune modification demandée'}, status=400)

    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        _, fiche_poste_ids, _, _, _ = _repair_activity_mappings()
        try:
            retenus = list(_registre_reparations(scoped_ouvrage_ids, fiche_poste_ids)
                           .filter(id__in=ids).values_list('id', flat=True))
        except (DjangoValidationError, ValueError):
            return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)
        plannings = list(_charger_activites(retenus).values())

        actor = _request_actor(request)

        # Changer d'activité ne doit pas contourner ses règles (cible / composants) :
        # les réparations dont la cible actuelle ne convient pas à la nouvelle activité sont refusées.
        refused = []
        deplacements = {}
        if new_fiche is not None:
            accepted = []
            for planning in plannings:
                change_fiche = planning.fiche_poste_id != new_fiche.id
                avec_missions = a_cible(table_objet(planning))
                if change_fiche and avec_missions and (
                        valeur_id(planning, 'activite_parente') or suivantes(planning).exists()):
                    refused.append({'id': str(planning.id), 'reason':
                                    "Réparation en plusieurs missions : l'activité ne peut pas être changée"})
                    continue
                autre_table = _table_imposee_par_fiche(planning, new_fiche) if change_fiche else None
                if autre_table:
                    if (table_objet(planning) == 'activites_recouvrement'
                            and PaiementForfaitaire.objects.filter(recouvrement_id=planning.id).exists()):
                        refused.append({'id': str(planning.id), 'reason':
                                        "Activité portant des paiements forfaitaires : elle doit rester un recouvrement."})
                        continue
                    deplacements[planning.id] = autre_table
                planning_composants = (
                    [str(c.id) for c in planning.composants_equipement.all()]
                    + [str(c.id) for c in planning.composants_point_eau.all()]
                ) if avec_missions else []
                try:
                    verifier_regles_fiche(
                        new_fiche, valeur(planning, 'cible_equipement'), valeur(planning, 'cible_point_eau'),
                        planning_composants)
                    accepted.append(planning)
                except ComposantsError as exc:
                    refused.append({'id': str(planning.id), 'reason': str(exc)})
            plannings = accepted

        updated = []
        with transaction.atomic():
            for planning in plannings:
                if planning.id in deplacements:
                    planning = deplacer_objet(planning, deplacements[planning.id])
                valeurs = {}
                if new_jour is not None:
                    valeurs['jour'] = new_jour
                if new_fiche is not None:
                    if getattr(planning, 'phase_id', None) and planning.fiche_poste_id != new_fiche.id:
                        valeurs['phase'] = None  # la phase appartient à l'ancienne activité
                    valeurs['fiche_poste'] = new_fiche
                    valeurs['type_activite'] = new_fiche.type_activites
                if has_validation:
                    valeurs['est_validee'] = validation
                    valeurs['statut'] = 'termine' if validation else 'en_cours'
                    valeurs['suite_a_donner'] = 'Termine' if validation else 'A suivre'
                enregistrer(planning, affecter(planning, **valeurs))
                updated.append(planning)
            if has_validation:
                for planning in updated:
                    if a_cible(table_objet(planning)):
                        synchroniser_cloture(planning, actor=actor)

        # Conversations de suivi : hors transaction, sans notifier en masse
        if has_validation:
            for planning in updated:
                if a_cible(table_objet(planning)) and (
                        valeur_id(planning, 'activite_parente') or est_reparation_a_phases(planning)):
                    continue  # conversation gérée par synchroniser_cloture
                if validation:
                    close_repair_conversation(
                        planning, actor=actor,
                        reason="Reparation marquee terminee depuis la vue consolidee.")
                else:
                    ensure_repair_conversation(planning, actor=actor, notify=False)

        updated_ids = {str(p.id) for p in updated}
        refused_ids = {r['id'] for r in refused}
        return JsonResponse({
            'success': True,
            'updated': len(updated),
            'ignored': [i for i in ids if i not in updated_ids and i not in refused_ids],
            'refused': refused,
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



# --------------------------------------------------------------------------- #
# Composants en masse (vue consolidée)
# --------------------------------------------------------------------------- #

def _fold(text):
    import unicodedata
    text = unicodedata.normalize('NFKD', text or '')
    return ''.join(c for c in text if not unicodedata.combining(c)).strip().lower()



def _cibles_deduites(planning_ids):
    """{activite_id: {'eq': {id: objet}, 'pe': {id: objet}}} déduit des détails puis des bons de livraison."""
    out = {}

    def add(pid, equipement, point_eau):
        entry = out.setdefault(str(pid), {'eq': {}, 'pe': {}})
        if equipement is not None:
            entry['eq'].setdefault(equipement.id, equipement)
        if point_eau is not None:
            entry['pe'].setdefault(point_eau.id, point_eau)

    for d in PlanningDetail.objects.filter(activite_id__in=planning_ids).select_related(
            'equipement_constitutif', 'point_eau').defer('equipement_constitutif__photos', 'point_eau__photos'):
        add(d.activite_id, d.equipement_constitutif, d.point_eau)
    for b in BonLivraison.objects.filter(activite_id__in=planning_ids).select_related(
            'equipement', 'point_eau').defer('equipement__photos', 'point_eau__photos'):
        add(b.activite_id, b.equipement, b.point_eau)
    return out


def _preparer_selection_composants(request, ids):
    """
    Activités de la sélection (dans le périmètre de l'utilisateur) avec leur cible et le catalogue
    de composants du type de cette cible.

    Retourne (lignes, sans_cible) : lignes = [{'planning', 'equipement', 'point_eau', 'type_nom',
    'catalogue': {nom_normalisé: (id, nom)}}] ; sans_cible = [{'id', 'reason'}].
    La cible enregistrée est prioritaire ; à défaut, on prend celle des détails / bons si elle est sans ambiguïté.
    """
    from apps.inspections.models import ComposantTypeEquipement, ComposantTypePointEau

    _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
    _, fiche_poste_ids, _, _, _ = _repair_activity_mappings()
    retenus = list(_registre_reparations(scoped_ouvrage_ids, fiche_poste_ids)
                   .filter(id__in=ids).values_list('id', flat=True))
    plannings = list(_charger_activites(retenus).values())
    deduites = _cibles_deduites([p.id for p in plannings])

    resolus, sans_cible = [], []
    for planning in plannings:
        if not a_cible(table_objet(planning)):
            sans_cible.append({'id': str(planning.id), 'reason': 'activité sans cible ni composants'})
            continue
        equipement = point_eau = None
        if valeur_id(planning, 'cible_equipement'):
            equipement = valeur(planning, 'cible_equipement')
        elif valeur_id(planning, 'cible_point_eau'):
            point_eau = valeur(planning, 'cible_point_eau')
        else:
            found = deduites.get(str(planning.id), {'eq': {}, 'pe': {}})
            if len(found['eq']) == 1 and not found['pe']:
                equipement = next(iter(found['eq'].values()))
            elif len(found['pe']) == 1 and not found['eq']:
                point_eau = next(iter(found['pe'].values()))
        if equipement is None and point_eau is None:
            sans_cible.append({'id': str(planning.id), 'reason': 'cible non précisée (ou ambiguë)'})
            continue
        resolus.append((planning, equipement, point_eau))

    # Catalogues des types concernés : une requête par famille
    type_eq_ids = {e.type_equipement_id for _, e, _ in resolus if e is not None and e.type_equipement_id}
    type_pe_ids = {p.type_point_eau_id for _, _, p in resolus if p is not None and p.type_point_eau_id}
    catalogues = {'eq': {}, 'pe': {}}
    for c in ComposantTypeEquipement.objects.filter(type_equipement_id__in=type_eq_ids):
        catalogues['eq'].setdefault(c.type_equipement_id, {})[_fold(c.nom_composant)] = (str(c.id), c.nom_composant)
    for c in ComposantTypePointEau.objects.filter(type_point_eau_id__in=type_pe_ids):
        catalogues['pe'].setdefault(c.type_point_eau_id, {})[_fold(c.nom_composant)] = (str(c.id), c.nom_composant)

    lignes = []
    for planning, equipement, point_eau in resolus:
        if equipement is not None:
            type_id, type_obj, cat = equipement.type_equipement_id, equipement.type_equipement, catalogues['eq']
        else:
            type_id, type_obj, cat = point_eau.type_point_eau_id, point_eau.type_point_eau, catalogues['pe']
        lignes.append({
            'planning': planning,
            'equipement': equipement,
            'point_eau': point_eau,
            'type_nom': getattr(type_obj, 'nom_type', '') or '',
            'catalogue': cat.get(type_id, {}) if type_id else {},
        })
    return lignes, sans_cible



def _lire_ids_selection(request):
    try:
        payload = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return None, None, JsonResponse({'success': False, 'error': 'Corps JSON invalide'}, status=400)
    ids = payload.get('ids') if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids:
        return None, None, JsonResponse({'success': False, 'error': 'ids est requis'}, status=400)
    ids = list(dict.fromkeys(str(i) for i in ids))
    if len(ids) > BULK_UPDATE_MAX:
        return None, None, JsonResponse(
            {'success': False, 'error': f'Maximum {BULK_UPDATE_MAX} réparations par opération'}, status=400)
    return payload, ids, None


@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_reparations_composants_selection(request):
    """
    Composants proposables pour une sélection : noms du catalogue des types des cibles,
    avec le nombre de réparations auxquelles chacun s'applique.
    """
    _, ids, erreur = _lire_ids_selection(request)
    if erreur:
        return erreur
    try:
        lignes, sans_cible = _preparer_selection_composants(request, ids)
    except (DjangoValidationError, ValueError):
        return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)

    noms = {}
    for ligne in lignes:
        for cle, (_, nom) in ligne['catalogue'].items():
            entry = noms.setdefault(cle, {'nom': nom, 'count': 0, 'types': set()})
            entry['count'] += 1
            entry['types'].add(ligne['type_nom'] or '—')
    return JsonResponse({
        'success': True,
        'total': len(lignes) + len(sans_cible),
        'avec_cible': len(lignes),
        'sans_cible': len(sans_cible),
        'composants': sorted(
            ({'cle': k, 'nom': v['nom'], 'count': v['count'], 'types': sorted(v['types'])} for k, v in noms.items()),
            key=lambda x: x['nom'].lower()),
    })


@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_reparations_bulk_composants(request):
    """
    Applique des composants (par nom) à une sélection de réparations.

    Corps : {"ids": [...], "noms": ["Plaque", ...], "mode": "ajouter" | "remplacer" | "vider"}
    Chaque nom n'est appliqué que s'il existe dans le catalogue du type de la cible de la réparation.
    Les règles de l'activité (composants obligatoires, un seul composant) sont respectées ;
    les réparations refusées sont renvoyées avec leur motif.
    """
    payload, ids, erreur = _lire_ids_selection(request)
    if erreur:
        return erreur
    mode = payload.get('mode') or 'ajouter'
    if mode not in ('ajouter', 'remplacer', 'vider'):
        return JsonResponse({'success': False, 'error': 'Mode invalide'}, status=400)
    noms = payload.get('noms') or []
    if mode != 'vider' and (not isinstance(noms, list) or not noms):
        return JsonResponse({'success': False, 'error': 'Choisissez au moins un composant'}, status=400)
    voulus = list(dict.fromkeys(_fold(n) for n in noms if _fold(n)))

    try:
        lignes, sans_cible = _preparer_selection_composants(request, ids)
    except (DjangoValidationError, ValueError):
        return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)

    refuses = list(sans_cible)
    updated = []
    with transaction.atomic():
        for ligne in lignes:
            planning = ligne['planning']
            catalogue = ligne['catalogue']
            existants = (
                [str(c.id) for c in planning.composants_equipement.all()]
                + [str(c.id) for c in planning.composants_point_eau.all()]
            )
            trouves = [catalogue[f][0] for f in voulus if f in catalogue]

            if mode == 'vider':
                finaux = []
            elif not trouves:
                refuses.append({
                    'id': str(planning.id),
                    'reason': f"aucun de ces composants dans le catalogue du type « {ligne['type_nom'] or '—'} »",
                })
                continue
            elif mode == 'remplacer':
                finaux = trouves
            else:  # ajouter
                finaux = list(dict.fromkeys(existants + trouves))

            try:
                verifier_regles_fiche(planning.fiche_poste, ligne['equipement'], ligne['point_eau'], finaux)
                # Enregistre aussi la cible déduite des détails quand elle n'était pas encore enregistrée
                apply_repair_target(planning, ligne['equipement'], ligne['point_eau'], finaux)
            except ComposantsError as exc:
                refuses.append({'id': str(planning.id), 'reason': str(exc)})
                continue
            updated.append(str(planning.id))

    return JsonResponse({
        'success': True,
        'updated': len(updated),
        'updated_ids': updated,
        'refused': refuses,
    })



@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_mission_suivante(request, planning_id):
    """Ajoute une mission suivante à une réparation (activité réalisée en plusieurs phases).

    Corps JSON : {"date": "AAAA-MM-JJ", "phase_id": "...", "employe_id": "...", "remarque": "...",
                  "participants": [...]}
    """
    try:
        data = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': 'Corps JSON invalide'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'success': False, 'error': 'Corps JSON invalide'}, status=400)
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        planning = _activite(planning_id, scoped_ouvrage_ids)
        if not planning:
            return JsonResponse({'success': False, 'error': 'Réparation introuvable'}, status=404)
        employe = None
        employe_id = (data.get('employe_id') or '').strip()
        if employe_id:
            employe = Employe.objects.filter(id=employe_id).first()
            if not employe:
                return JsonResponse({'success': False, 'error': 'Employé introuvable'}, status=404)
        mission = creer_mission_suivante(
            planning,
            date=parse_date_mg(data.get('date')),
            employe=employe,
            phase_id=(data.get('phase_id') or '').strip() or None,
            remarque=(data.get('remarque') or '').strip(),
            participant_ids=_normalize_participant_ids(data.get('participants')),
        )
        racine = _activite(valeur_id(mission, 'activite_parente'))
        return JsonResponse({
            'success': True,
            'mission_id': str(mission.id),
            'reparation': resume_reparation(racine),
            'message': 'Mission suivante ajoutée au planning',
        })
    except MissionError as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    except IntegrityError as exc:
        return _reponse_integrite(exc)
    except (DjangoValidationError, ValueError):
        return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)


@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_marquer_reparation_terminee(request, planning_id):
    """API pour marquer une réparation comme terminée"""
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        planning = _activite(planning_id, scoped_ouvrage_ids)
        if planning is None:
            return JsonResponse({
                'success': False,
                'error': 'Planning introuvable'
            }, status=404)

        if a_cible(table_objet(planning)) and (
                valeur_id(planning, 'activite_parente') or est_reparation_a_phases(planning)):
            # Réparation en plusieurs missions : seule la phase finale clôt la réparation.
            with transaction.atomic():
                terminee = marquer_mission(planning, True, actor=_request_actor(request))
            return JsonResponse({
                'success': True,
                'reparation_terminee': terminee,
                'message': 'Réparation terminée' if terminee
                else 'Mission terminée ; la réparation reste ouverte jusqu\'à la phase finale',
            })

        # Garder les deux représentations historiques du statut cohérentes.
        with transaction.atomic():
            enregistrer(planning, affecter(planning, est_validee=True, statut='termine', suite_a_donner='Termine'))
        close_repair_conversation(
            planning,
            actor=_request_actor(request),
            reason="Reparation marquee terminee depuis le suivi reparations.",
        )

        return JsonResponse({
            'success': True,
            'reparation_terminee': True,
            'message': 'Réparation marquée comme terminée'
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)


@mobile_auth_required
@csrf_exempt
@require_http_methods(["POST"])
def api_marquer_reparation_non_terminee(request, planning_id):
    '''API pour marquer une reparation comme non terminee'''
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        planning = _activite(planning_id, scoped_ouvrage_ids)
        if planning is None:
            return JsonResponse({
                'success': False,
                'error': 'Planning introuvable'
            }, status=404)

        if a_cible(table_objet(planning)) and (
                valeur_id(planning, 'activite_parente') or est_reparation_a_phases(planning)):
            with transaction.atomic():
                marquer_mission(planning, False, actor=_request_actor(request))
            return JsonResponse({'success': True, 'message': 'Mission marquee comme non terminee'})

        # Garder les deux représentations historiques du statut cohérentes.
        with transaction.atomic():
            enregistrer(planning, affecter(planning, est_validee=False, statut='en_cours', suite_a_donner='A suivre'))
        ensure_repair_conversation(planning, actor=_request_actor(request), notify=True)

        return JsonResponse({
            'success': True,
            'message': 'Reparation marquee comme non terminee'
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)


@csrf_exempt
@require_http_methods(["POST"])
def api_livrer_reparation(request, planning_id):
    """Livre les bons d'une réparation et génère le PDF de bon de livraison."""
    try:
        planning = _activite(planning_id)
        if planning is None:
            return JsonResponse({
                'success': False,
                'error': 'Planning introuvable'
            }, status=404)

        if not est_validee(planning):
            return JsonResponse({
                'success': False,
                'error': "La réparation doit être validée avant livraison."
            }, status=400)

        payload = {}
        if request.body:
            try:
                payload = json.loads(request.body)
            except Exception:
                payload = {}

        bon_ids = payload.get('bon_ids') if isinstance(payload, dict) else None
        bons_qs = BonLivraison.objects.filter(
            activite_id=planning.id,
            utilise=False,
            retour=False
        ).select_related(
            'activite',
            'activite__employe',
            'activite__ouvrage',
            'designation',
            'point_eau',
            'equipement',
        ).defer('activite__ouvrage__photo', 'point_eau__photos', 'equipement__photos')

        if isinstance(bon_ids, list) and bon_ids:
            bons_qs = bons_qs.filter(id__in=bon_ids)

        bons_list = list(bons_qs)
        if not bons_list:
            return JsonResponse({
                'success': False,
                'error': "Aucun bon de livraison non livré à traiter."
            }, status=400)

        from apps.inventory.models import FicheStock
        from apps.planning.utils import generer_numero_bon
        from apps.planning.views_livraisons import (
            _compute_stock_avant_pour_bon_livraison,
            _resolve_base_from_magasin_text,
            generer_bon_livraison_pdf,
        )

        stocks_avant = {}
        for bon in bons_list:
            stock_actuel = _compute_stock_avant_pour_bon_livraison(bon)
            stocks_avant[str(bon.id)] = stock_actuel

        for bon in bons_list:
            bon.utilise = True
            bon.date_utilisation = timezone.now()
            if not bon.numero_bon:
                bon.numero_bon = generer_numero_bon(type_bon='livraison')
            bon.save()

            if bon.designation and bon.quantite and bon.magasin:
                base = _resolve_base_from_magasin_text(bon.magasin)
                if base:
                    FicheStock.objects.create(
                        designation=bon.designation,
                        base=base,
                        quantity=bon.quantite,
                        operation_type='livraison',
                        operation_date=timezone.now().astimezone(TZ_MG).date(),
                        notes=f'BonLivraison ID: {bon.id} - Livraison depuis réparations - BL {bon.numero_bon or "N/A"}',
                        reference=bon.numero_bon
                    )

        pdf_buffer = generer_bon_livraison_pdf(bons_list, stocks_avant)
        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename=bon_livraison_reparation_{timezone.now().astimezone(TZ_MG).strftime("%Y%m%d_%H%M")}.pdf'
        return response
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)


@csrf_exempt
@require_http_methods(["POST"])
def api_utiliser_pieces_transferees_reparation(request, planning_id):
    """Marque directement les bons de pièces déjà transférées comme livrés et utilisés, sans PDF."""
    try:
        planning = _activite(planning_id)
        if planning is None:
            return JsonResponse({
                'success': False,
                'error': 'Planning introuvable'
            }, status=404)
        actor = _request_actor(request)

        payload = {}
        if request.body:
            try:
                payload = json.loads(request.body)
            except Exception:
                payload = {}

        bon_ids = payload.get('bon_ids') if isinstance(payload, dict) else None
        bons_qs = BonLivraison.objects.filter(
            activite_id=planning.id,
            utilise=False,
            retour=False,
        ).select_related('designation')

        if isinstance(bon_ids, list) and bon_ids:
            bons_qs = bons_qs.filter(id__in=bon_ids)

        bons_list = list(bons_qs)
        if not bons_list:
            return JsonResponse({
                'success': False,
                'error': "Aucun bon de pièce transférée à enregistrer sur cette réparation."
            }, status=400)

        with transaction.atomic():
            from apps.planning.utils import generer_numero_bon

            processed_bon_ids = []
            for bon in bons_list:
                bon.utilise = True
                if not bon.date_utilisation:
                    bon.date_utilisation = timezone.now()
                if not bon.numero_bon:
                    bon.numero_bon = generer_numero_bon(type_bon='livraison')
                bon.save()
                processed_bon_ids.append(str(bon.id))

            if not est_validee(planning):
                enregistrer(planning, affecter(planning, est_validee=True))

        close_repair_conversation(
            planning,
            actor=actor,
            reason="Pieces transferees enregistrees comme utilisees depuis le suivi reparations.",
        )

        if processed_bon_ids:
            message = (
                f"{len(processed_bon_ids)} pièce(s) transférée(s) marquée(s) livrée(s) "
                f"et utilisée(s) sans PDF. Réparation validée et terminée."
            )
        else:
            message = "Les pièces transférées étaient déjà enregistrées. Réparation validée et terminée."

        return JsonResponse({
            'success': True,
            'message': message,
            'processed_bon_ids': processed_bon_ids,
            'processed_count': len(processed_bon_ids),
        })
    except IntegrityError as e:
        return _reponse_integrite(e)
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_export_reparations_excel(request):
    """Export Excel des réparations (vue tableau) avec activité et remarque."""
    try:
        # Filtres
        region_id = request.GET.get('region_id', 'all')
        district_id = request.GET.get('district_id', 'all')
        commune_id = request.GET.get('commune_id', 'all')
        employe_id = (request.GET.get('employe_id') or 'all').strip()
        activite_id = (request.GET.get('activite_id') or request.GET.get('activite') or 'all').strip()
        recherche = request.GET.get('recherche', '').strip()
        grading_filter = request.GET.get('grading', 'all')
        statut_filter = request.GET.get('statut', 'all')
        annee_filter = request.GET.get('annee', 'all')

        try:
            annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
        except (TypeError, ValueError):
            annee_int = None

        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({'success': False, 'error': "Aucun ouvrage accessible pour cette organisation"}, status=404)

        # Mapping activités de réparation
        _, fiche_poste_ids, _, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()
        if not fiche_poste_ids:
            return JsonResponse({'success': False, 'error': "Aucune activité de réparation configurée"}, status=400)

        # Ouvrages filtrés (même logique que la vue)
        ouvrages_qs = Ouvrage.objects.filter(
            id__in=scoped_ouvrage_ids,
            type_ouvrage__existe=True
        ).select_related('type_ouvrage').distinct()

        if commune_id and commune_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune_id=commune_id
            ).distinct()
        elif district_id and district_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district_id=district_id
            ).distinct()
        elif region_id and region_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
            ).distinct()

        if recherche:
            ouvrages_qs = ouvrages_qs.filter(nom_ouvrage__icontains=recherche)
        ouvrages_qs = _filter_ouvrages_queryset_by_responsable_employe(
            ouvrages_qs,
            employe_id,
        )

        ouvrages = list(ouvrages_qs[:500])
        ouvrage_ids = [o.id for o in ouvrages]
        if not ouvrage_ids:
            return JsonResponse({'success': False, 'error': "Aucun ouvrage trouvé pour les filtres"}, status=404)

        gestionnaire_ids = get_user_accessible_gestionnaire_ids(request.user)
        organisation_id = _get_selected_organisation_id(request, gestionnaire_ids)

        # Localisation par ouvrage (premier point d'eau)
        point_eaux = PointEau.objects.filter(ouvrage_id__in=ouvrage_ids).select_related(
            'parcelle__village__fokontany__commune__district__region'
        ).defer('photos')
        loc_by_ouvrage = {}
        for pe in point_eaux:
            if pe.ouvrage_id in loc_by_ouvrage:
                continue
            commune_nom = district_nom = region_nom = 'Non defini'
            if pe.parcelle and pe.parcelle.village and pe.parcelle.village.fokontany and pe.parcelle.village.fokontany.commune:
                c = pe.parcelle.village.fokontany.commune
                commune_nom = c.nom_commune
                if c.district:
                    district_nom = c.district.nom_district
                    if c.district.region:
                        region_nom = c.district.region.nom_region
            loc_by_ouvrage[pe.ouvrage_id] = {
                'commune': commune_nom,
                'district': district_nom,
                'region': region_nom,
            }

        # Modalité active par ouvrage
        modalites = _get_scoped_modalites_queryset(
            organisation_id,
            gestionnaire_ids,
            annee=annee_int,
        ).filter(ouvrage_id__in=ouvrage_ids)
        modalite_by_ouvrage = {}
        for m in modalites:
            label = 'Non défini'
            if m.modalitepaiement == 'forfaitaire':
                label = 'Forfaitaire'
            elif m.modalitepaiement == 'au_volume':
                label = 'Au volume'
            elif m.modalitepaiement == 'mixte':
                label = 'Mixte'
            elif m.modalitepaiement == 'cotisation_annuelle':
                label = 'Cotisation annuelle'
            modalite_by_ouvrage[m.ouvrage_id] = label

        # Réparations base (pour grading et export)
        tz_madagascar = TZ_MG
        today = timezone.now().astimezone(tz_madagascar).date()
        # Registre + tables métier (une réparation = sa 1re mission), en dicts.
        reparations = _lignes_grading(ouvrage_ids, fiche_poste_ids, annee=annee_int)
        employes_par_id = {
            e.id: e for e in Employe.objects.filter(id__in={r['employe_id'] for r in reparations if r['employe_id']})
        }
        ouvrages_par_id = {o.id: o for o in ouvrages}

        # Calcul grading par ouvrage: uniquement sur les reparations non validees
        stats_by_ouvrage = {}
        for o in ouvrages:
            stats_by_ouvrage[o.id] = []

        for rep in reparations:
            if rep['ouvrage_id'] in stats_by_ouvrage:
                stats_by_ouvrage[rep['ouvrage_id']].append(rep)

        grading_by_ouvrage = {}
        for ouvrage_id, ouvrage_reparations in stats_by_ouvrage.items():
            grading_by_ouvrage[ouvrage_id] = get_repair_workflow_grading_from_plannings(
                ouvrage_reparations,
                fiche_poste_to_activite_nom=fiche_poste_to_activite_nom,
            )['code']

        # Filtre grading (sur les ouvrages)
        if grading_filter and grading_filter != 'all':
            allowed_ouvrage_ids = {oid for oid, g in grading_by_ouvrage.items() if g == grading_filter}
            ouvrages = [o for o in ouvrages if o.id in allowed_ouvrage_ids]
            ouvrage_ids = [o.id for o in ouvrages]

        # Filtre statut (pour déterminer le "dernier" planning retenu)
        def _statut_rep(rep):
            if rep['estvalide']:
                return 'validee', 'Validée'
            if rep['date']:
                date_aware = rep['date'] if rep['date'].tzinfo else timezone.make_aware(rep['date'])
                date_obj = date_aware.astimezone(tz_madagascar).date()
                if date_obj > today:
                    return 'planifiee', 'Planifiée'
            return 'en_cours', 'En cours'

        reparations_filtrees = []
        for rep in reparations:
            statut_val, _ = _statut_rep(rep)
            if statut_filter and statut_filter != 'all' and statut_val != statut_filter:
                continue
            if rep['ouvrage_id'] not in ouvrage_ids:
                continue
            reparations_filtrees.append(rep)

        # Dernière réparation par ouvrage (date la plus récente)
        latest_rep_by_ouvrage = {}
        for rep in reparations_filtrees:
            if not rep['ouvrage_id']:
                continue
            current = latest_rep_by_ouvrage.get(rep['ouvrage_id'])
            if current is None:
                latest_rep_by_ouvrage[rep['ouvrage_id']] = rep
                continue
            rep_date = rep['date'] or timezone.now()
            cur_date = current['date'] or timezone.now()
            if rep_date > cur_date:
                latest_rep_by_ouvrage[rep['ouvrage_id']] = rep

        # Une seule ligne par ouvrage (feuille 1)
        rows = []
        for ouvrage in ouvrages:
            loc = loc_by_ouvrage.get(ouvrage.id, {'region': 'Non defini', 'district': 'Non defini', 'commune': 'Non defini'})
            latest_rep = latest_rep_by_ouvrage.get(ouvrage.id)

            date_dernier = ''
            activite = ''
            remarque = ''
            explication_grading = ''
            statut_dernier = ''
            assigne_a = ''

            if latest_rep:
                if latest_rep['date']:
                    date_aware = latest_rep['date'] if latest_rep['date'].tzinfo else timezone.make_aware(latest_rep['date'])
                    date_dernier = date_aware.astimezone(tz_madagascar).strftime('%d/%m/%Y')
                activite = fiche_poste_to_activite_nom.get(latest_rep['fiche_poste_id'], '') if latest_rep['fiche_poste_id'] else ''
                remarque = latest_rep['remarque'] or ''
                if activite and remarque:
                    explication_grading = f"{activite} - {remarque}"
                else:
                    explication_grading = activite or remarque or ''
                _, statut_dernier = _statut_rep(latest_rep)
                employe_dernier = employes_par_id.get(latest_rep['employe_id'])
                assigne_a = (employe_dernier.surnom or employe_dernier.nom or '') if employe_dernier else ''

            rows.append({
                'region': loc.get('region', 'Non defini'),
                'district': loc.get('district', 'Non defini'),
                'commune': loc.get('commune', 'Non defini'),
                'ouvrage': ouvrage.nom_ouvrage,
                'type_ouvrage': ouvrage.type_ouvrage.nom_type_ouvrage if ouvrage.type_ouvrage else 'Non defini',
                'modalite': modalite_by_ouvrage.get(ouvrage.id, 'Non défini'),
                'grading': grading_by_ouvrage.get(ouvrage.id, ''),
                'date_dernier': date_dernier,
                'statut_dernier': statut_dernier,
                'activite': activite,
                'remarque': remarque,
                'explication_grading': explication_grading,
                'assigne_a': assigne_a,
            })

        rows.sort(key=lambda r: (r['region'], r['district'], r['commune'], r['ouvrage']))

        # Feuille 2: toutes les réparations (terminées ou non)
        reparations_detail_rows = []
        reparations_detail_all = [
            r for r in reparations
            if r['ouvrage_id'] in ouvrage_ids
        ]
        for rep in reparations_detail_all:
            ouvrage = ouvrages_par_id.get(rep['ouvrage_id'])
            if not ouvrage:
                continue

            loc = loc_by_ouvrage.get(ouvrage.id, {'region': 'Non defini', 'district': 'Non defini', 'commune': 'Non defini'})
            activite_nom = fiche_poste_to_activite_nom.get(rep['fiche_poste_id'], '') if rep['fiche_poste_id'] else ''
            statut_val, statut_label = _statut_rep(rep)
            employe_rep = employes_par_id.get(rep['employe_id'])
            date_prevue = ''
            if rep['date']:
                date_aware = rep['date'] if rep['date'].tzinfo else timezone.make_aware(rep['date'])
                date_prevue = date_aware.astimezone(tz_madagascar).strftime('%d/%m/%Y')

            reparations_detail_rows.append({
                'region': loc.get('region', 'Non defini'),
                'district': loc.get('district', 'Non defini'),
                'commune': loc.get('commune', 'Non defini'),
                'ouvrage': ouvrage.nom_ouvrage,
                'type_ouvrage': ouvrage.type_ouvrage.nom_type_ouvrage if ouvrage.type_ouvrage else 'Non defini',
                'modalite': modalite_by_ouvrage.get(ouvrage.id, 'Non défini'),
                'grading': grading_by_ouvrage.get(ouvrage.id, ''),
                'statut': statut_label,
                'date_prevue': date_prevue,
                'activite': activite_nom or '',
                'remarque': rep['remarque'] or '',
                'assigne_a': (employe_rep.surnom or employe_rep.nom or '') if employe_rep else '',
                'bilan': rep['bilan'] or '',
                'suite_a_donner': rep['suite_a_donner'] or '',
            })

        reparations_detail_rows.sort(
            key=lambda r: (r['region'], r['district'], r['commune'], r['ouvrage'], r['date_prevue'])
        )

        # Génération Excel (2 feuilles)
        wb = Workbook()
        ws = wb.active
        ws.title = "Synthese Ouvrages"

        headers = [
            'Région', 'District', 'Commune', 'Ouvrage', 'Type ouvrage', 'Modalité',
            'Dernier grading', 'Date dernier planning', 'Statut dernier planning',
            'Explication grading', 'Activité', 'Remarque', 'Assigné à'
        ]
        ws.append(headers)

        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal='center', vertical='center')

        for r in rows:
            ws.append([
                r['region'],
                r['district'],
                r['commune'],
                r['ouvrage'],
                r['type_ouvrage'],
                r['modalite'],
                r['grading'],
                r['date_dernier'],
                r['statut_dernier'],
                r['explication_grading'],
                r['activite'],
                r['remarque'],
                r['assigne_a'],
            ])

        # Largeurs utiles
        widths = {
            1: 20, 2: 22, 3: 22, 4: 30, 5: 18, 6: 16, 7: 14, 8: 18,
            9: 20, 10: 55, 11: 30, 12: 45, 13: 16
        }
        for col_idx, width in widths.items():
            ws.column_dimensions[chr(64 + col_idx)].width = width

        # Feuille 2: détail réparations
        ws2 = wb.create_sheet(title="Reparations Detail")
        headers2 = [
            'Région', 'District', 'Commune', 'Ouvrage', 'Type ouvrage', 'Modalité',
            'Grading', 'Statut', 'Date prévue', 'Activité', 'Remarque',
            'Assigné à', 'Bilan', 'Suite à donner'
        ]
        ws2.append(headers2)
        for col_idx in range(1, len(headers2) + 1):
            cell = ws2.cell(row=1, column=col_idx)
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal='center', vertical='center')

        for r in reparations_detail_rows:
            ws2.append([
                r['region'],
                r['district'],
                r['commune'],
                r['ouvrage'],
                r['type_ouvrage'],
                r['modalite'],
                r['grading'],
                r['statut'],
                r['date_prevue'],
                r['activite'],
                r['remarque'],
                r['assigne_a'],
                r['bilan'],
                r['suite_a_donner'],
            ])

        widths2 = {
            1: 20, 2: 22, 3: 22, 4: 30, 5: 18, 6: 16, 7: 12, 8: 14,
            9: 14, 10: 28, 11: 45, 12: 16, 13: 30, 14: 30
        }
        for col_idx, width in widths2.items():
            ws2.column_dimensions[chr(64 + col_idx)].width = width

        filename = f"reparations_tableau_{timezone.now().astimezone(TZ_MG).strftime('%Y%m%d_%H%M%S')}.xlsx"
        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        wb.save(response)
        return response

    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_stats_reparations(request):
    """API pour les statistiques de reparations par statut"""
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({
                'success': True,
                'stats': {
                    'signalees': 0,
                    'planifiees': 0,
                    'en_cours': 0,
                    'terminees': 0,
                    'validees': 0,
                }
            })

        # Recuperer les filtres de la requete
        region_id = request.GET.get('region_id', 'all')
        district_id = request.GET.get('district_id', 'all')
        commune_id = request.GET.get('commune_id', 'all')
        ouvrage_id = request.GET.get('ouvrage_id', 'all')
        employe_id = (request.GET.get('employe_id') or 'all').strip()
        grading = request.GET.get('grading', 'all')
        annee_filter = request.GET.get('annee', 'all')
        try:
            annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
        except (TypeError, ValueError):
            annee_int = None

        # Recuperer tous les ouvrages de l'organisation avec modalite active
        # et type_ouvrage.existe = true
        ouvrages_qs = Ouvrage.objects.filter(
            id__in=scoped_ouvrage_ids,
            type_ouvrage__existe=True  # Seulement les ouvrages qui existent
        ).distinct()

        # Appliquer les filtres geographiques via PointEau
        if ouvrage_id and ouvrage_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(id=ouvrage_id)
        elif commune_id and commune_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune_id=commune_id
            ).distinct()
        elif district_id and district_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district_id=district_id
            ).distinct()
        elif region_id and region_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
            ).distinct()
        ouvrages_qs = _filter_ouvrages_queryset_by_responsable_employe(
            ouvrages_qs,
            employe_id,
        )

        # Réparations (1res missions) de tous les ouvrages filtrés : une seule lecture groupée
        repair_activities, fiche_poste_ids, _, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()
        tous_ouvrages_ids = list(ouvrages_qs.values_list('id', flat=True))
        reparations_par_ouvrage = {}
        for ligne in _lignes_grading(tous_ouvrages_ids, fiche_poste_ids, annee=annee_int):
            reparations_par_ouvrage.setdefault(ligne['ouvrage_id'], []).append(ligne)

        # Si filtre par grading, calculer le grading de chaque ouvrage et filtrer
        if grading and grading != 'all':
            ouvrages_filtres = []
            for ouvrage_id in tous_ouvrages_ids:
                ouvrage_grading = get_repair_workflow_grading_from_plannings(
                    reparations_par_ouvrage.get(ouvrage_id, []),
                    fiche_poste_to_activite_nom=fiche_poste_to_activite_nom,
                )['code']

                # Filtrer selon le grading demande
                if ouvrage_grading == grading:
                    ouvrages_filtres.append(ouvrage_id)

            ouvrages_ids = ouvrages_filtres
        else:
            ouvrages_ids = tous_ouvrages_ids

        reparations = [r for oid in ouvrages_ids for r in reparations_par_ouvrage.get(oid, [])]

        # Pour simplifier:
        # - validees: validée
        # - en_cours: non validée et date passee
        # - signalees/planifiees: non validée et date future
        tz_madagascar = TZ_MG
        today = timezone.now().astimezone(tz_madagascar).date()

        validees = 0
        en_cours = 0
        planifiees = 0

        for rep in reparations:
            if rep['estvalide']:
                validees += 1
            elif rep['date']:
                date_aware = rep['date'] if rep['date'].tzinfo else timezone.make_aware(rep['date'])
                date_mg = date_aware.astimezone(tz_madagascar)
                if date_mg.date() < today:
                    en_cours += 1
                else:
                    planifiees += 1
            else:
                en_cours += 1

        return JsonResponse({
            'success': True,
            'stats': {
                'signalees': 0,  # Non utilise dans ce workflow
                'planifiees': planifiees,
                'en_cours': en_cours,
                'terminees': 0,  # Non utilise dans ce workflow
                'validees': validees,
            }
        })
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_stats_grading(request):
    """API pour les statistiques de grading"""
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({
                'success': True,
                'stats': {
                    'grade_a': 0,
                    'grade_b': 0,
                    'grade_b_panne': 0,
                    'grade_c': 0,
                    'grade_d': 0,
                    'grade_d_panne': 0,
                }
            })

        # Recuperer les filtres de la requete
        region_id = request.GET.get('region_id', 'all')
        district_id = request.GET.get('district_id', 'all')
        commune_id = request.GET.get('commune_id', 'all')
        ouvrage_id = request.GET.get('ouvrage_id', 'all')
        employe_id = (request.GET.get('employe_id') or 'all').strip()
        activite_id = (request.GET.get('activite_id') or request.GET.get('activite') or 'all').strip()
        grading = request.GET.get('grading', 'all')
        annee_filter = request.GET.get('annee', 'all')
        try:
            annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
        except (TypeError, ValueError):
            annee_int = None

        # Recuperer tous les ouvrages de l'organisation avec modalite active
        # et type_ouvrage.existe = true
        ouvrages_qs = Ouvrage.objects.filter(
            id__in=scoped_ouvrage_ids,
            type_ouvrage__existe=True  # Seulement les ouvrages qui existent
        ).distinct()

        # Appliquer les filtres geographiques via PointEau
        if ouvrage_id and ouvrage_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(id=ouvrage_id)
        elif commune_id and commune_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune_id=commune_id
            ).distinct()
        elif district_id and district_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district_id=district_id
            ).distinct()
        elif region_id and region_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
            ).distinct()
        ouvrages_qs = _filter_ouvrages_queryset_by_responsable_employe(
            ouvrages_qs,
            employe_id,
        )

        repair_activities, fiche_poste_ids, _, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()
        filtre_activite = activite_id if activite_id and activite_id != 'all' else None
        ouvrages_liste = list(ouvrages_qs)
        reparations_par_ouvrage = {}
        for ligne in _lignes_grading([o.id for o in ouvrages_liste], fiche_poste_ids, annee=annee_int,
                                     fiche_poste_id=filtre_activite):
            reparations_par_ouvrage.setdefault(ligne['ouvrage_id'], []).append(ligne)

        # Compter par grading
        grade_a = 0
        grade_b = 0
        grade_b_panne = 0
        grade_c = 0
        grade_d = 0
        grade_d_panne = 0

        for ouvrage in ouvrages_liste:
            # Calculer le grading de cet ouvrage
            reparations = reparations_par_ouvrage.get(ouvrage.id, [])

            if filtre_activite and not reparations:
                continue

            ouvrage_grading = get_repair_workflow_grading_from_plannings(
                reparations,
                fiche_poste_to_activite_nom=fiche_poste_to_activite_nom,
            )['code']

            # Si filtre par grading, ne compter que les ouvrages correspondants
            if grading and grading != 'all' and ouvrage_grading != grading:
                continue

            # Incrementer le compteur correspondant
            if ouvrage_grading == 'A':
                grade_a += 1
            elif ouvrage_grading == 'D_panne':
                grade_d_panne += 1
            elif ouvrage_grading == 'D':
                grade_d += 1
            elif ouvrage_grading == 'B_panne':
                grade_b_panne += 1
            elif ouvrage_grading == 'B':
                grade_b += 1
            elif ouvrage_grading == 'C':
                grade_c += 1

        return JsonResponse({
            'success': True,
            'stats': {
                'grade_a': grade_a,
                'grade_b': grade_b,
                'grade_b_panne': grade_b_panne,
                'grade_c': grade_c,
                'grade_d': grade_d,
                'grade_d_panne': grade_d_panne,
            }
        })
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_ouvrages_avec_modalites(request):
    """API pour lister les ouvrages avec leurs modalites et reparations"""

    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({
                'success': True,
                'ouvrages': [],
                'total': 0
            })

        # Recuperer les filtres de la requete
        region_id = request.GET.get('region_id', 'all')
        district_id = request.GET.get('district_id', 'all')
        commune_id = request.GET.get('commune_id', 'all')
        employe_id = (request.GET.get('employe_id') or 'all').strip()
        recherche = request.GET.get('recherche', '').strip()
        annee_filter = request.GET.get('annee', 'all')
        try:
            annee_int = int(annee_filter) if annee_filter and annee_filter != 'all' else None
        except (TypeError, ValueError):
            annee_int = None

        gestionnaire_ids = get_user_accessible_gestionnaire_ids(request.user)
        organisation_id = _get_selected_organisation_id(request, gestionnaire_ids)

        # Requete de base - ouvrages avec modalites actives de l'organisation
        # et type_ouvrage.existe = true
        ouvrages_qs = Ouvrage.objects.filter(
            id__in=scoped_ouvrage_ids,
            type_ouvrage__existe=True  # Seulement les ouvrages qui existent
        ).select_related('type_ouvrage').distinct()

        # Appliquer les filtres geographiques via PointEau
        if commune_id and commune_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune_id=commune_id
            ).distinct()
        elif district_id and district_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district_id=district_id
            ).distinct()
        elif region_id and region_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
            ).distinct()

        # Appliquer filtre de recherche par nom
        if recherche:
            ouvrages_qs = ouvrages_qs.filter(nom_ouvrage__icontains=recherche)
        ouvrages_qs = _filter_ouvrages_queryset_by_responsable_employe(
            ouvrages_qs,
            employe_id,
        )

        # Limiter a 500 resultats
        ouvrages_qs = ouvrages_qs[:500]

        ouvrages_data = []
        tz_madagascar = TZ_MG

        # Recuperer les activites de reparation
        repair_activities, fiche_poste_ids, _, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()
        modalite_map = {}
        for modalite in _get_scoped_modalites_queryset(
            organisation_id,
            gestionnaire_ids,
            annee=annee_int,
        ).filter(
            ouvrage_id__in=ouvrages_qs.values_list('id', flat=True)
        ).order_by('ouvrage_id', 'date_debut', 'created_at'):
            modalite_map.setdefault(modalite.ouvrage_id, modalite)

        ouvrage_ids = list(ouvrages_qs.values_list('id', flat=True))
        reparations_par_ouvrage = {}
        for ligne in _lignes_grading(ouvrage_ids, fiche_poste_ids, annee=annee_int):
            reparations_par_ouvrage.setdefault(ligne['ouvrage_id'], []).append(ligne)
        from apps.organization.services_population import population_par_ouvrage
        population_map = population_par_ouvrage(ouvrage_ids)
        latest_measures_qs = (
            DebitSourceMesure.objects.filter(ouvrage_id__in=ouvrage_ids)
            .select_related('ouvrage')
            .order_by('ouvrage_id', '-date_visite', '-created_at')
        )
        latest_measure_by_ouvrage = {}
        for measure in latest_measures_qs:
            latest_measure_by_ouvrage.setdefault(measure.ouvrage_id, measure)

        for ouvrage in ouvrages_qs:
            # Récupérer la modalité de gestion active
            modalite_active = modalite_map.get(ouvrage.id)

            modalite_paiement_label = 'Non défini'
            if modalite_active:
                # Récupérer le libellé de la modalité de paiement
                if modalite_active.modalitepaiement == 'forfaitaire':
                    modalite_paiement_label = 'Forfaitaire'
                elif modalite_active.modalitepaiement == 'au_volume':
                    modalite_paiement_label = 'Au volume'
                elif modalite_active.modalitepaiement == 'mixte':
                    modalite_paiement_label = 'Mixte'
                elif modalite_active.modalitepaiement == 'cotisation_annuelle':
                    modalite_paiement_label = 'Cotisation annuelle'

            # Commune via point d'eau
            point_eau = PointEau.objects.filter(ouvrage=ouvrage).select_related(
                'parcelle__village__fokontany__commune__district'
            ).defer('photos').first()

            commune_nom = district_nom = region_nom = None
            if point_eau and point_eau.parcelle and point_eau.parcelle.village:
                v = point_eau.parcelle.village
                if v.fokontany and v.fokontany.commune:
                    commune_nom = v.fokontany.commune.nom_commune
                    if v.fokontany.commune.district:
                        district_nom = v.fokontany.commune.district.nom_district
                        if v.fokontany.commune.district.region:
                            region_nom = v.fokontany.commune.district.region.nom_region

            # Calculer statistiques de reparations pour cet ouvrage
            reparations = reparations_par_ouvrage.get(ouvrage.id, [])

            grading_info = get_repair_workflow_grading_from_plannings(
                reparations,
                fiche_poste_to_activite_nom=fiche_poste_to_activite_nom,
            )
            grading = grading_info['code']
            grading_badge = grading_info['badge']

            stats = {
                'total': len(reparations),
                'signalee': 0,
                'en_cours': sum(1 for r in reparations if not r['estvalide']),
                'terminee': 0,
                'validee': sum(1 for r in reparations if r['estvalide'])
            }

            latest_debit_measure = latest_measure_by_ouvrage.get(ouvrage.id)
            debit_context = _get_ouvrage_debit_context(
                ouvrage,
                latest_debit_measure.date_visite if latest_debit_measure else timezone.localdate(),
            )
            debit_threshold = debit_context.get('seuil_minimum')
            debit_value = latest_debit_measure.debit_l_s if latest_debit_measure else None
            debit_delta = None
            debit_alert = False
            debit_status = 'inconnu'

            if latest_debit_measure:
                previous_measure = (
                    DebitSourceMesure.objects.filter(
                        ouvrage_id=ouvrage.id,
                        date_visite__lt=latest_debit_measure.date_visite,
                    )
                    .order_by('-date_visite', '-created_at')
                    .first()
                )
                if previous_measure and previous_measure.debit_l_s is not None and latest_debit_measure.debit_l_s is not None:
                    debit_delta = latest_debit_measure.debit_l_s - previous_measure.debit_l_s
                debit_status = _get_debit_status_label(latest_debit_measure, debit_context, debit_delta)
                debit_alert = bool(
                    debit_threshold is not None
                    and debit_value is not None
                    and Decimal(str(debit_value)) < Decimal(str(debit_threshold))
                )

            ouvrages_data.append({
                'id': str(ouvrage.id),
                'nom': ouvrage.nom_ouvrage,
                'type': ouvrage.type_ouvrage.nom_type_ouvrage if ouvrage.type_ouvrage else 'Non defini',
                'commune': commune_nom or 'Non defini',
                'district': district_nom or 'Non defini',
                'region': region_nom or 'Non defini',
                'modalite': modalite_paiement_label,
                'population_desservie': population_map.get(str(ouvrage.id)),
                'grading': grading,
                'grading_badge': grading_badge,
                'reparations_stats': stats,
                'est_saisonnier': ouvrage.estsaisonnier if hasattr(ouvrage, 'estsaisonnier') else False,
                'debit_source': {
                    'has_measure': bool(latest_debit_measure),
                    'debit_l_s': float(debit_value) if debit_value is not None else None,
                    'date_visite': latest_debit_measure.date_visite.isoformat() if latest_debit_measure and latest_debit_measure.date_visite else '',
                    'threshold_l_s': float(debit_threshold) if debit_threshold is not None else None,
                    'delta_vs_prev': float(debit_delta) if debit_delta is not None else None,
                    'status': debit_status,
                    'is_alert': debit_alert,
                    'comparative_label': debit_context.get('comparative_label', ''),
                    'page_url': f"/plannings/debits-source/?ouvrage={ouvrage.id}",
                },
            })

        # Filtrer par grading si specifie
        grading_filter = request.GET.get('grading', 'all')
        if grading_filter and grading_filter != 'all':
            ouvrages_data = [o for o in ouvrages_data if o['grading'] == grading_filter]

        return JsonResponse({
            'success': True,
            'ouvrages': ouvrages_data,
            'total': len(ouvrages_data)
        })

    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_communes_reparations_summary(request):
    """API pour lister les statistiques reparations par commune"""
    try:
        _, scoped_ouvrage_ids = _get_scoped_ouvrage_ids_for_request(request)
        if not scoped_ouvrage_ids:
            return JsonResponse({'success': True, 'communes': [], 'total': 0})

        # Recuperer les filtres de la requete
        region_id = request.GET.get('region_id', 'all')
        district_id = request.GET.get('district_id', 'all')
        commune_id = request.GET.get('commune_id', 'all')
        employe_id = (request.GET.get('employe_id') or 'all').strip()
        recherche = request.GET.get('recherche', '').strip()
        grading_filter = request.GET.get('grading', 'all')
        statut_filter = request.GET.get('statut', 'all')

        # Requete de base - ouvrages avec modalites actives de l'organisation
        # et type_ouvrage.existe = true
        ouvrages_qs = Ouvrage.objects.filter(
            id__in=scoped_ouvrage_ids,
            type_ouvrage__existe=True
        ).distinct()

        # Appliquer les filtres geographiques via PointEau
        if commune_id and commune_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune_id=commune_id
            ).distinct()
        elif district_id and district_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district_id=district_id
            ).distinct()
        elif region_id and region_id != 'all':
            ouvrages_qs = ouvrages_qs.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
            ).distinct()

        # Appliquer filtre de recherche par nom
        if recherche:
            ouvrages_qs = ouvrages_qs.filter(nom_ouvrage__icontains=recherche)
        ouvrages_qs = _filter_ouvrages_queryset_by_responsable_employe(
            ouvrages_qs,
            employe_id,
        )

        ouvrages_ids = list(ouvrages_qs.values_list('id', flat=True))
        if not ouvrages_ids:
            return JsonResponse({'success': True, 'communes': [], 'total': 0})

        # Mapping ouvrage -> commune/district/region (premier point d'eau)
        point_eaux = PointEau.objects.filter(
            ouvrage_id__in=ouvrages_ids
        ).select_related(
            'parcelle__village__fokontany__commune__district__region'
        ).defer('photos').order_by('id')

        ouvrage_location = {}
        for pe in point_eaux:
            if pe.ouvrage_id in ouvrage_location:
                continue
            commune = None
            district = None
            region = None
            if pe.parcelle and pe.parcelle.village and pe.parcelle.village.fokontany:
                commune = pe.parcelle.village.fokontany.commune
                if commune and commune.district:
                    district = commune.district
                    if district.region:
                        region = district.region

            ouvrage_location[pe.ouvrage_id] = {
                'commune_id': str(commune.id) if commune else None,
                'commune_nom': commune.nom_commune if commune else 'Non defini',
                'district_nom': district.nom_district if district else 'Non defini',
                'region_nom': region.nom_region if region else 'Non defini'
            }

        # Recuperer les activites de reparation
        _, fiche_poste_ids, _, fiche_poste_to_activite_nom, _ = _repair_activity_mappings()
        # Une réparation = sa 1re mission (les missions suivantes étaient comptées avant la refonte).
        plannings = _lignes_grading(ouvrages_ids, fiche_poste_ids)

        # Preparer stats par ouvrage
        ouvrage_stats = {}
        for ouvrage_id in ouvrages_ids:
            ouvrage_stats[ouvrage_id] = {
                'total_reparations': 0,
                'validees': 0,
                'non_validees': 0,
                'plannings': []
            }

        for rep in plannings:
            oid = rep['ouvrage_id']
            stats = ouvrage_stats.get(oid)
            if not stats:
                continue

            stats['total_reparations'] += 1
            if rep['estvalide']:
                stats['validees'] += 1
            else:
                stats['non_validees'] += 1
            stats['plannings'].append(rep)

        # Agreger par commune
        communes_data = {}
        for ouvrage_id in ouvrages_ids:
            stats = ouvrage_stats.get(ouvrage_id) or {}

            grading = get_repair_workflow_grading_from_plannings(
                stats.get('plannings', []),
                fiche_poste_to_activite_nom=fiche_poste_to_activite_nom,
            )['code']

            # Filtre grading si present
            if grading_filter and grading_filter != 'all' and grading != grading_filter:
                continue

            # Filtre statut si present
            if statut_filter and statut_filter != 'all':
                if statut_filter == 'signalee' and stats.get('total_reparations', 0) == 0:
                    continue
                if statut_filter == 'planifiee' and stats.get('non_validees', 0) == 0:
                    continue
                if statut_filter == 'en_cours' and stats.get('non_validees', 0) == 0:
                    continue
                if statut_filter == 'terminee' and stats.get('validees', 0) == 0:
                    continue
                if statut_filter == 'validee' and stats.get('validees', 0) == 0:
                    continue

            loc = ouvrage_location.get(ouvrage_id) or {
                'commune_id': None,
                'commune_nom': 'Non defini',
                'district_nom': 'Non defini',
                'region_nom': 'Non defini'
            }
            commune_key = loc['commune_id'] or f"none-{loc['commune_nom']}"

            if commune_key not in communes_data:
                communes_data[commune_key] = {
                    'commune_id': loc['commune_id'],
                    'commune': loc['commune_nom'],
                    'district': loc['district_nom'],
                    'region': loc['region_nom'],
                    'total_ouvrages': 0,
                    'grade_a': 0,
                    'grade_b': 0,
                    'grade_b_panne': 0,
                    'grade_c': 0,
                    'grade_d': 0,
                    'grade_d_panne': 0,
                    'reparations_terminees': 0,
                    'reparations_autres': 0,
                    'reparations_total': 0
                }

            row = communes_data[commune_key]
            row['total_ouvrages'] += 1
            if grading == 'A':
                row['grade_a'] += 1
            elif grading == 'B':
                row['grade_b'] += 1
            elif grading == 'B_panne':
                row['grade_b_panne'] += 1
            elif grading == 'D':
                row['grade_d'] += 1
            elif grading == 'D_panne':
                row['grade_d_panne'] += 1
            elif grading == 'C':
                row['grade_c'] += 1

            row['reparations_terminees'] += stats.get('validees', 0)
            row['reparations_autres'] += stats.get('non_validees', 0)
            row['reparations_total'] += stats.get('total_reparations', 0)

        communes_list = sorted(
            communes_data.values(),
            key=lambda item: (item.get('region') or '', item.get('district') or '', item.get('commune') or '')
        )

        return JsonResponse({
            'success': True,
            'communes': communes_list,
            'total': len(communes_list)
        })
    except Exception as e:
        import traceback
        return JsonResponse({
            'success': False,
            'error': str(e),
            'traceback': traceback.format_exc()
        }, status=500)



@require_http_methods(["GET"])
def api_composants_cible_reparation(request):
    """Composants proposables pour un équipement ou un point d'eau (catalogue de son type)."""
    equipement_id = (request.GET.get('equipement_id') or '').strip()
    point_eau_id = (request.GET.get('point_eau_id') or '').strip()
    if bool(equipement_id) == bool(point_eau_id):
        return JsonResponse(
            {'success': False, 'error': "Indiquez soit equipement_id, soit point_eau_id"}, status=400)
    # Activité facultative : restreint la liste à ses composants admis (ex. anti-rouille).
    fiche_poste_id = (request.GET.get('fiche_poste_id') or '').strip()
    try:
        from apps.employees.models_evaluation import FichePoste
        fiche = FichePoste.objects.filter(id=fiche_poste_id).first() if fiche_poste_id else None
        if equipement_id:
            cible = EquipementConstitutif.objects.select_related('type_equipement').get(id=equipement_id)
            composants = composants_disponibles(equipement=cible, fiche=fiche)
        else:
            cible = PointEau.objects.select_related('type_point_eau').get(id=point_eau_id)
            composants = composants_disponibles(point_eau=cible, fiche=fiche)
    except (EquipementConstitutif.DoesNotExist, PointEau.DoesNotExist):
        return JsonResponse({'success': False, 'error': 'Cible introuvable'}, status=404)
    except DjangoValidationError:
        return JsonResponse({'success': False, 'error': 'Identifiant invalide'}, status=400)
    type_obj = (cible.type_equipement if equipement_id else cible.type_point_eau)
    return JsonResponse({
        'success': True,
        'composants': composants,
        # Le catalogue dépend du TYPE de la cible : on le nomme pour que l'écran l'affiche
        'type_defini': bool(type_obj),
        'type_nom': getattr(type_obj, 'nom_type', '') or '',
    })
