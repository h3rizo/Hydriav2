"""
Workflow de saisie comptable manuelle (separe de BaseDiameX).
"""

import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.billing.models import Fournisseur
from apps.organization.models import Base, Compte, Journal, Ouvrage

from apps.employees.permissions import can_override_saisie_controls

from .charte_verification import verifier_charte_compte
from .controle_indemnites_saisie import apercu_indemnite_point, controler_indemnite_saisie
from .models import DiameXTemporaire, SaisieComptable
from .pointage_ecritures import COMPTE_INDEMNITES
from .saisie_indemnites import (
    TYPES_INDEMNITE,
    composer_libelle_indemnite,
    resoudre_ou_creer_fournisseur_abonne,
    type_indemnite_attendu_pour_ouvrage,
    type_indemnite_par_defaut,
)
from .saisie_articles import (
    DETAIL_MAX,
    appliquer_effets,
    composer_detail,
    compte_concerne,
    enregistrer_articles,
    parse_articles,
)
from . import views as legacy_views

DEROGATION_MOTIF_MIN = 10

# Ces recettes sont creees et exportees depuis la page Transactions temporaires.
# Les autoriser ici créerait des lignes en double lors de l'export DiameX.
COMPTES_EXPORTES_TRANSACTION_TEMPORAIRE = frozenset({'707401', '748411'})
JOURNAL_PERS_CODE = '00PERS'
JOURNAL_PERS_NOM = 'Personnel'


def _get_user_organisation_id(user):
    try:
        return user.employe.base.organisation_id
    except Exception:
        return None


def _get_scoped_bases_queryset(user):
    qs = Base.objects.select_related('organisation').all()
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(organisation_id=organisation_id)
    if getattr(user, 'is_superuser', False):
        return qs
    if not organisation_id:
        return qs.none()
    return qs.none()


def _journal_ferme(journal):
    """Un journal fermé est signalé par « (fermé) » dans son nom (aucun champ dédié en base)."""
    name = unicodedata.normalize('NFKD', journal.nom_journal or '')
    name = ''.join(c for c in name if not unicodedata.combining(c)).casefold()
    return bool(re.search(r'\bfermee?s?\b', name))


def _get_scoped_journaux_queryset(user):
    qs = Journal.objects.select_related('base', 'base__organisation').all()
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(base__organisation_id=organisation_id)
    if getattr(user, 'is_superuser', False):
        return qs
    if not organisation_id:
        return qs.none()
    return qs.none()


def _assurer_journaux_pers(user):
    """Garantit le journal technique 00PERS sur les bases autorisees.

    La migration initialise les bases existantes ; cette verification evite aussi
    qu'une base ajoutee plus tard, ou une migration non appliquee, rende le choix
    indisponible dans le workflow.
    """
    base_ids = _get_scoped_bases_queryset(user).values_list('id', flat=True)
    for base_id in base_ids:
        if not Journal.objects.filter(
            base_id=base_id, code__iexact=JOURNAL_PERS_CODE
        ).exists():
            Journal.objects.create(
                base_id=base_id,
                code=JOURNAL_PERS_CODE,
                nom_journal=JOURNAL_PERS_NOM,
            )


def _get_scoped_comptes_queryset(user):
    qs = Compte.objects.select_related('organisation').all()
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(organisation_id=organisation_id)
    if getattr(user, 'is_superuser', False):
        return qs
    if not organisation_id:
        return qs.none()
    return qs.none()


def _get_scoped_employes_pour_pers(user):
    """Employes actifs dont le surnom peut etre utilise dans le champ PERS."""
    from apps.employees.models import Employe

    qs = Employe.objects.filter(
        date_debauchage__actif=True,
    ).select_related('base').order_by('surnom', 'nom', 'prenom', 'base__nom_base')
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(base__organisation_id=organisation_id)
    if getattr(user, 'is_superuser', False):
        return qs
    return qs.none()


def _get_scoped_ouvrages_queryset(user):
    """Ouvrages utilisables par l'organisation de l'utilisateur pour les libelles guides."""
    # Ne charger que les champs utilisés par ce workflow. Certains environnements
    # ont des migrations optionnelles non appliquees : eviter de rendre la page
    # indisponible a cause d'une colonne comme Ouvrage.avec_bureau.
    qs = Ouvrage.objects.select_related('type_ouvrage').only(
        'id', 'nom_ouvrage', 'type_ouvrage', 'type_ouvrage__nom_type_ouvrage'
    ).all()
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(
            modalites_gestion__gestionnaire_id=organisation_id,
            modalites_gestion__date_fin__isnull=True,
        ).distinct().order_by('nom_ouvrage')
    if getattr(user, 'is_superuser', False):
        return qs.order_by('nom_ouvrage')
    return qs.none()


def _get_scoped_points_eau_queryset(user, ouvrage_id=None):
    """Points d'eau avec IDXLS, dans le perimetre des ouvrages autorises."""
    from apps.billing.models import PointEau

    ouvrages = _get_scoped_ouvrages_queryset(user)
    qs = PointEau.objects.filter(
        ouvrage_id__in=ouvrages.values('id'),
        idxls__isnull=False,
    ).exclude(idxls='').select_related('ouvrage__type_ouvrage', 'type_point_eau').only(
        'id',
        'idxls',
        'nomabonne',
        'code_point_eau',
        'ouvrage',
        'type_point_eau',
        'ouvrage__id',
        'ouvrage__nom_ouvrage',
        'ouvrage__type_ouvrage',
        'ouvrage__type_ouvrage__nom_type_ouvrage',
        'type_point_eau__id',
        'type_point_eau__nom_type',
    )
    if ouvrage_id:
        qs = qs.filter(ouvrage_id=ouvrage_id)
    return qs.order_by('ouvrage__nom_ouvrage', 'idxls', 'nomabonne')


def _get_scoped_saisie_queryset(user):
    qs = SaisieComptable.objects.select_related(
        'base', 'journal', 'compte', 'created_by', 'validated_by'
    )
    organisation_id = _get_user_organisation_id(user)
    if organisation_id:
        return qs.filter(base__organisation_id=organisation_id)
    if getattr(user, 'is_superuser', False):
        return qs
    if not organisation_id:
        return qs.none()
    return qs.none()


def _get_current_employe(user):
    try:
        return user.employe
    except Exception:
        return None


workflow_pointage_tiers = legacy_views.workflow_pointage_tiers
api_workflow_pointage_tiers = legacy_views.api_workflow_pointage_tiers
api_workflow_depointage_tiers = legacy_views.api_workflow_depointage_tiers
workflow_soldes_reels = legacy_views.workflow_soldes_reels
api_workflow_soldes_reels_save = legacy_views.api_workflow_soldes_reels_save
api_details_solde = legacy_views.api_details_solde


def _parse_date(value):
    if not value:
        return None
    try:
        return timezone.datetime.strptime(str(value), '%Y-%m-%d').date()
    except Exception:
        return None


def _erreur_annee(d, libelle='Date reçu'):
    """Annee saisie sur 2 chiffres (0026 au lieu de 2026) : DiameX recevait
    DateM 01/12/0026 et Rec 1 (aucune ligne ce mois-la)."""
    if d is None:
        return ''
    annee_max = timezone.localdate().year + 1
    if 2000 <= d.year <= annee_max:
        return ''
    return (f"{libelle} : année {d.year:04d} invalide, saisissez l'année sur 4 chiffres "
            f"(entre 2000 et {annee_max}).")


def _parse_decimal(value, default='0'):
    raw_value = default if value in (None, '') else value
    try:
        return Decimal(str(raw_value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _extract_fournisseur_idxls(value):
    if not value:
        return None
    cleaned = str(value).strip()
    if cleaned.isdigit():
        return cleaned
    match = re.match(r'^(\d+)\b', cleaned)
    if match:
        return match.group(1)
    return None


# Valeurs de la colonne Fin acceptees par DiameX (historique BaseDiameX).
VALEURS_FIN = ('RL Activités', 'RL Autres', 'FAN', 'MEB')
VALEURS_ACTIV = ('EHAVAVSKJ', 'EHAFNVSKJ', 'EHATANSKJ', 'EHATRANSKJ')
# Activ par defaut selon le nom de la base, quand Base.volet n'est pas renseigne
# (ex. "Vavatenina IA", "Tana IA").
_ACTIV_PAR_NOM_BASE = (('vavatenina', 'EHAVAVSKJ'), ('fenerive', 'EHAFNVSKJ'), ('tana', 'EHATANSKJ'))


def activ_par_defaut(base):
    """EHAVAVSKJ (Vavatenina), EHAFNVSKJ (Fenerive), EHATANSKJ (Tana), sinon ''."""
    if base is None:
        return ''
    volet = (getattr(base, 'volet', '') or '').strip().upper()
    if volet in VALEURS_ACTIV:
        return volet
    nom = unicodedata.normalize('NFD', getattr(base, 'nom_base', '') or '')
    nom = nom.encode('ascii', 'ignore').decode().casefold()
    for motif, valeur in _ACTIV_PAR_NOM_BASE:
        if motif in nom:
            return valeur
    return ''


def _normalize_financement(value):
    """Normalise une valeur Fin sans masquer une faute d'accent ou de libellé."""
    normalized = unicodedata.normalize('NFKC', str(value or ''))
    return ' '.join(normalized.split()).casefold()


def _serialize_saisie(entry):
    return {
        'id': str(entry.id),
        'base': entry.base.nom_base if entry.base else '',
        'journal': entry.journal.nom_journal if entry.journal else '',
        'journal_code': entry.journal.code if entry.journal else '',
        'compte_code': entry.compte_code or '',
        'compte_nom': entry.compte.nom_compte if entry.compte else '',
        'date_m': entry.date_m.isoformat() if entry.date_m else '',
        'description': entry.description or '',
        'montant_in': float(entry.montant_in or 0),
        'montant_out': float(entry.montant_out or 0),
        'fournisseur': entry.fournisseur or '',
        'detail': entry.detail or '',
        'statut': entry.statut,
        'conforme': bool(entry.conforme),
        'errors_count': len(entry.erreurs_validation or []),
        'warnings_count': len(entry.avertissements_validation or []),
        'created_at': entry.created_at.isoformat() if entry.created_at else '',
        'created_by': (
            entry.created_by.nom_complet
            if entry.created_by and hasattr(entry.created_by, 'nom_complet')
            else (entry.created_by.nom_employe if entry.created_by else '')
        ),
    }


def _serializer_transaction_temporaire(transaction):
    fournisseur = getattr(transaction, 'fournisseur', None)
    return {
        'id': transaction.id,
        'journal_code': transaction.journal_code or '',
        'type_transaction': transaction.type_transaction,
        'date_m': transaction.date_m.isoformat() if transaction.date_m else '',
        'date_rec': transaction.date_rec.isoformat() if transaction.date_rec else '',
        'description': transaction.description or '',
        'montant_in': float(transaction.montant_in or 0),
        'montant_out': float(transaction.montant_out or 0),
        'compte_code': transaction.compte_code or '',
        'statut': transaction.statut,
        'fournisseur': (
            str(fournisseur.idxls)
            if fournisseur is not None and fournisseur.idxls is not None else ''
        ),
        'notes': transaction.notes or '',
    }


def _fournisseur_pour_transaction(valeur, fournisseur_obj=None):
    """Retrouve le Fournisseur Django a partir du code ou du nom saisi."""
    if fournisseur_obj is not None:
        return fournisseur_obj
    raw_value = '' if valeur is None else str(valeur).strip()
    if not raw_value:
        return None
    idxls = _extract_fournisseur_idxls(raw_value)
    if idxls:
        try:
            return Fournisseur.objects.filter(idxls=int(idxls)).first()
        except (TypeError, ValueError):
            return None
    return Fournisseur.objects.filter(nom_fournisseur__iexact=raw_value).first()


def _notes_transaction(source_saisie_id=None, fournisseur_valeur='', fournisseur_obj=None,
                       validation=None, derogation_motif=''):
    """Conserve la provenance et le tiers sans ajouter de colonne en base."""
    raw_value = '' if fournisseur_valeur is None else str(fournisseur_valeur).strip()
    idxls = _extract_fournisseur_idxls(raw_value)
    if fournisseur_obj is not None:
        code = (
            str(fournisseur_obj.idxls)
            if fournisseur_obj.idxls is not None else (idxls or '')
        )
        nom = fournisseur_obj.nom_fournisseur or ''
    else:
        code = idxls or ''
        nom = '' if idxls else raw_value
        if idxls and '-' in raw_value:
            nom = raw_value.split('-', 1)[1].strip()

    data = {
        'source_saisie_id': str(source_saisie_id) if source_saisie_id else None,
        'fournisseur_code': code,
        'fournisseur_nom': nom,
    }
    if validation is not None:
        data['erreurs_validation'] = list(validation.get('errors') or [])
        data['derogeables'] = list(validation.get('derogeables') or [])
    if derogation_motif:
        data['derogation_motif'] = derogation_motif
    return json.dumps(data, ensure_ascii=False)


def _preparer_indemnite(normalized, rules):
    """Resolut le fournisseur abonne et compose le libelle 621102."""
    if normalized['compte_code'] != COMPTE_INDEMNITES or not normalized.get('indemnite_point_eau'):
        return
    fournisseur_abonne, fournisseur_cree = resoudre_ou_creer_fournisseur_abonne(
        normalized['indemnite_nom_abonne'], normalized['indemnite_ouvrage']
    )
    normalized['fournisseur'] = str(fournisseur_abonne.idxls)
    normalized['fournisseur_obj'] = fournisseur_abonne
    normalized['description'] = composer_libelle_indemnite(
        normalized['indemnite_nom_abonne'],
        normalized['indemnite_type'],
        normalized['indemnite_point_eau'],
        normalized['indemnite_ouvrage'],
    )
    rules.append(
        f"Fournisseur abonné {fournisseur_abonne.idxls} "
        f"({'créé' if fournisseur_cree else 'retrouvé'})."
    )


def _creer_transaction_temporaire(donnees, created_by, validated_by, source_saisie_id=None,
                                  validation=None, derogation_motif=''):
    """Cree la ligne DiameXTemporaire destinee a la page d'export Access."""
    fournisseur = _fournisseur_pour_transaction(
        donnees.get('fournisseur'), donnees.get('fournisseur_obj')
    )
    base = donnees.get('base')
    journal = donnees.get('journal')
    compte = donnees.get('compte')
    montant_in = donnees.get('montant_in') or 0
    montant_out = donnees.get('montant_out') or 0
    return DiameXTemporaire.objects.create(
        fournisseur=fournisseur,
        type_transaction='recette' if montant_in > 0 else 'depense',
        journal_code=getattr(journal, 'code', '') or '',
        date_m=donnees['date_m'],
        date_rec=donnees.get('date_rec') or donnees['date_m'],
        description=donnees['description'],
        montant_in=float(montant_in),
        montant_out=float(montant_out),
        compte_code=donnees.get('compte_code') or getattr(compte, 'compte', '') or '',
        pers=donnees.get('pers') or '',
        detail=donnees.get('detail') or '',
        info=donnees.get('info') or '',
        prog=donnees.get('prog') or getattr(base, 'prog_diamex', '') or '',
        activ=donnees.get('activ') or activ_par_defaut(base),
        fin=donnees.get('fin') or '',
        statut='valide',
        created_by=created_by,
        validated_by=validated_by,
        validated_at=timezone.now(),
        notes=_notes_transaction(
            source_saisie_id=source_saisie_id,
            fournisseur_valeur=donnees.get('fournisseur'),
            fournisseur_obj=fournisseur,
            validation=validation,
            derogation_motif=derogation_motif,
        ),
    )


def _donnees_depuis_saisie(entry):
    """Convertit une saisie existante en donnees pour l'export temporaire."""
    return {
        'base': entry.base,
        'journal': entry.journal,
        'compte': entry.compte,
        'compte_code': entry.compte_code or getattr(entry.compte, 'compte', '') or '',
        'date_m': entry.date_m,
        'date_rec': entry.date_rec or entry.date_m,
        'description': entry.description or '',
        'montant_in': entry.montant_in or 0,
        'montant_out': entry.montant_out or 0,
        'pers': entry.pers or '',
        'detail': entry.detail or '',
        'info': entry.info or '',
        'fin': entry.fin or '',
        'activ': entry.activ or '',
        'prog': entry.prog or '',
        'fournisseur': entry.fournisseur or '',
    }


def _objet_par_id(queryset, valeur):
    """Objet du queryset, ou None si l'identifiant est vide ou mal forme (filter(id='') leve une erreur sur un UUID)."""
    valeur = str(valeur or '').strip()
    if not valeur:
        return None
    try:
        return queryset.filter(id=valeur).first()
    except (ValidationError, ValueError):
        return None


def _validate_saisie_payload(payload, user):
    errors = []
    warnings = []
    rules = []
    derogeables = []  # controles metier : bloquants, mais un directeur peut valider malgre eux

    base = _objet_par_id(_get_scoped_bases_queryset(user), payload.get('base_id'))
    if not base:
        errors.append('Base invalide ou non autorisee.')

    journal = _objet_par_id(_get_scoped_journaux_queryset(user), payload.get('journal_id'))
    if not journal:
        errors.append('Journal invalide ou non autorise.')
    elif base and journal.base_id != base.id:
        errors.append('Le journal selectionne ne correspond pas a la base.')
    elif _journal_ferme(journal):
        errors.append('Ce journal est ferme : choisir un journal ouvert.')

    compte = _objet_par_id(_get_scoped_comptes_queryset(user), payload.get('compte_id'))
    if not compte:
        errors.append('Compte cat invalide ou non autorise.' if payload.get('compte_id')
                      else 'Compte cat obligatoire : le choisir dans la liste.')

    # DiameX ne retient que la date de reception (DateM = 1er du mois, calcule a
    # l'export) : le formulaire n'affiche plus qu'elle, la date du mouvement la suit.
    date_rec = _parse_date(payload.get('date_rec'))
    date_m = _parse_date(payload.get('date_m')) or date_rec
    if not date_m:
        errors.append('Date reçu invalide (format attendu YYYY-MM-DD).')
    if not date_rec:
        date_rec = date_m
    erreur_annee = _erreur_annee(date_rec) or _erreur_annee(date_m)
    if erreur_annee:
        errors.append(erreur_annee)

    description = (payload.get('description') or '').strip()
    if not description:
        errors.append('Description obligatoire.')

    montant_in = _parse_decimal(payload.get('montant_in'), default='0')
    montant_out = _parse_decimal(payload.get('montant_out'), default='0')
    if montant_in is None or montant_out is None:
        errors.append('Montants invalides.')
        montant_in = Decimal('0')
        montant_out = Decimal('0')

    if montant_in < 0 or montant_out < 0:
        errors.append('Les montants ne peuvent pas etre negatifs.')

    if montant_in > 0 and montant_out > 0:
        errors.append('Saisir soit un montant In soit un montant Out, pas les deux.')
    if montant_in == 0 and montant_out == 0:
        errors.append('Saisir un montant (In ou Out).')
    if compte and compte.compte == COMPTE_INDEMNITES and montant_in > 0:
        errors.append(f'Compte {COMPTE_INDEMNITES} : montant Out seulement (indemnité versée).')

    pers = (payload.get('pers') or '').strip()
    # PERS n'est renseigne que si le journal ou le compte est 00PERS : sinon efface
    if pers and not (
        (compte and (compte.compte or '').upper().startswith('00PERS'))
        or (journal and (journal.code or '').upper().startswith('00PERS'))
    ):
        warnings.append('PERS efface : réservé au journal ou au compte 00PERS.')
        pers = ''
    detail = (payload.get('detail') or '').strip()
    info = (payload.get('info') or '').strip()
    fin = (payload.get('fin') or '').strip()
    if fin:
        fin_permis = next(
            (v for v in VALEURS_FIN if _normalize_financement(v) == _normalize_financement(fin)),
            None,
        )
        if fin_permis is None:
            errors.append(f"Fin « {fin} » non permis : choisir parmi {', '.join(VALEURS_FIN)}.")
        else:
            fin = fin_permis
    activ = (payload.get('activ') or '').strip()
    if activ:
        activ_permis = next((v for v in VALEURS_ACTIV if v.casefold() == activ.casefold()), None)
        if activ_permis is None:
            errors.append(f"Activite « {activ} » non permise : choisir parmi {', '.join(VALEURS_ACTIV)}.")
        else:
            activ = activ_permis
    prog = (payload.get('prog') or '').strip()
    fournisseur = (payload.get('fournisseur') or '').strip()

    if base:
        if not prog and base.prog_diamex:
            prog = base.prog_diamex
            rules.append('Prog auto-rempli depuis la base.')
        if not activ and activ_par_defaut(base):
            activ = activ_par_defaut(base)
            rules.append('Activ auto-rempli depuis la base.')

    if compte:
        compte_code = compte.compte or ''
        if compte_code in COMPTES_EXPORTES_TRANSACTION_TEMPORAIRE:
            errors.append(
                f'Le compte {compte_code} est exporte avec la page Transactions temporaires : '
                'ne pas le saisir dans ce workflow.'
            )
        rules.append(f"Compte cat: {compte_code or 'non renseigne'} - {compte.nom_compte}")

        financement_attendu = (compte.financement or '').strip()
        if financement_attendu:
            rules.append(f'Financement attendu: {financement_attendu}')
            if not fin:
                errors.append(
                    f'Financement obligatoire pour ce compte : saisir « {financement_attendu} » dans Fin.'
                )
            elif _normalize_financement(fin) != _normalize_financement(financement_attendu):
                errors.append(
                    f'Financement incorrect : « {fin} » saisi, « {financement_attendu} » attendu pour ce compte.'
                )

        if compte.fournisseur_obligatoire:
            rules.append('Fournisseur obligatoire pour ce compte.')
            if not fournisseur:
                errors.append('Fournisseur obligatoire pour ce compte cat.')

        if compte.employe_obligatoire:
            rules.append('Compte employe: detail/pers recommande.')
            if not detail and not pers:
                errors.append('Detail ou Personne est obligatoire pour un compte employe.')

        if compte.necessite_ouvrage:
            rules.append('Compte necessitant un ouvrage dans la description.')

        charte_type = (compte.charte_verification or '').strip()
        if charte_type and compte_code not in COMPTES_EXPORTES_TRANSACTION_TEMPORAIRE:
            rules.append(f'Charte active: {charte_type}')
            charte_result = verifier_charte_compte(description, charte_type, compte_code)
            if not charte_result.get('conforme', False):
                for err in charte_result.get('erreurs', []):
                    errors.append(f'Charte: {err}')

        if compte.fournisseur_obligatoire and description:
            try:
                from .views_verification_fournisseurs import verifier_format_charte_fournisseur
                fournisseur_idxls = _extract_fournisseur_idxls(fournisseur)
                fournisseur_check = verifier_format_charte_fournisseur(
                    description,
                    fournisseur_idxls=fournisseur_idxls,
                    compte_code=compte_code
                )
                if not fournisseur_check.get('conforme', True):
                    for err in fournisseur_check.get('erreurs', []):
                        errors.append(f'Pattern fournisseur: {err}')
                rules.append('Pattern fournisseur (page verification fournisseurs) applique.')
            except Exception:
                warnings.append('Verification fournisseur detaillee indisponible pour le moment.')

        if compte.employe_obligatoire and description:
            try:
                from .views_verification_unifiee import (
                    PATTERNS_PAIEMENTS_EMPLOYES,
                    verifier_pattern_description,
                )
                pattern_ok, _, _ = verifier_pattern_description(description, PATTERNS_PAIEMENTS_EMPLOYES)
                if not pattern_ok:
                    warnings.append(
                        'Description employe non reconnue par les patterns de verification employes.'
                    )
                rules.append('Patterns paiements employes (verification unifiee) appliques.')
            except Exception:
                warnings.append('Patterns employes indisponibles pour le moment.')

    # 00PERS : le tiers/personne est indispensable, que 00PERS soit
    # selectionne comme compte ou comme journal.
    pers_obligatoire_00pers = (
        (compte and (compte.compte or '').upper().startswith('00PERS'))
        or (journal and (journal.code or '').upper().startswith('00PERS'))
    )
    if pers_obligatoire_00pers:
        rules.append('PERS obligatoire pour 00PERS.')
        if not pers:
            errors.append('Personne (PERS) obligatoire pour le compte ou le journal 00PERS.')

    indemnite_ouvrage_id = str(payload.get('indemnite_ouvrage_id') or '').strip()
    indemnite_point_eau_id = str(payload.get('indemnite_point_eau_id') or '').strip()
    indemnite_nom_abonne = str(payload.get('indemnite_nom_abonne') or '').strip()
    indemnite_type = str(payload.get('indemnite_type') or '').strip().upper()
    indemnite_ouvrage = None
    indemnite_point_eau = None
    indemnite_selection_active = bool(
        compte and compte.compte == COMPTE_INDEMNITES and (
            indemnite_ouvrage_id or indemnite_point_eau_id
            or indemnite_nom_abonne or indemnite_type
        )
    )

    if indemnite_selection_active:
        if not indemnite_ouvrage_id or not indemnite_point_eau_id:
            errors.append('Pour 621102, choisir a la fois un ouvrage et un point d\'eau avec IDXLS.')
        else:
            indemnite_ouvrage = _objet_par_id(_get_scoped_ouvrages_queryset(user), indemnite_ouvrage_id)
            indemnite_point_eau = _objet_par_id(_get_scoped_points_eau_queryset(user), indemnite_point_eau_id)
            if not indemnite_ouvrage:
                errors.append('Ouvrage 621102 invalide ou non autorise.')
            if not indemnite_point_eau:
                errors.append('Point d\'eau 621102 invalide, sans IDXLS ou non autorise.')

            if not indemnite_type and indemnite_ouvrage:
                indemnite_type = type_indemnite_attendu_pour_ouvrage(indemnite_ouvrage) or ''
            if indemnite_point_eau:
                if not indemnite_nom_abonne:
                    indemnite_nom_abonne = (indemnite_point_eau.nomabonne or '').strip()
                if not indemnite_type:
                    indemnite_type = type_indemnite_par_defaut(indemnite_point_eau)

            if not indemnite_nom_abonne:
                errors.append('Pour 621102, renseigner le nom de l\'abonné.')
            if indemnite_type not in TYPES_INDEMNITE:
                errors.append('Pour 621102, choisir un type d\'indemnité RBF ou PMH.')
            if indemnite_ouvrage and indemnite_type in TYPES_INDEMNITE:
                attendu = type_indemnite_attendu_pour_ouvrage(indemnite_ouvrage)
                if attendu and indemnite_type != attendu:
                    errors.append(
                        f"Pour cet ouvrage, le type d'indemnité doit être {attendu}."
                    )

            if indemnite_ouvrage and indemnite_point_eau:
                if indemnite_point_eau.ouvrage_id != indemnite_ouvrage.id:
                    errors.append('Le point d\'eau selectionne n\'appartient pas a l\'ouvrage selectionne.')
                if description:
                    description_folded = description.casefold()
                    if indemnite_ouvrage.nom_ouvrage.casefold() not in description_folded:
                        errors.append('Le libelle 621102 doit contenir le nom de l\'ouvrage selectionne.')
                    if indemnite_nom_abonne and indemnite_nom_abonne.casefold() not in description_folded:
                        errors.append('Le libelle 621102 doit contenir le nom de l\'abonné selectionne.')
                    if indemnite_type in TYPES_INDEMNITE:
                        marqueur = f'Indemnité {indemnite_type}{indemnite_point_eau.idxls}'.casefold()
                        if marqueur not in description_folded:
                            errors.append(
                                'Le libelle 621102 doit contenir le type et l\'IDXLS du point d\'eau selectionne.'
                            )

    if compte and compte.compte == COMPTE_INDEMNITES and date_m and montant_out and montant_out > 0:
        try:
            controle = controler_indemnite_saisie(description, date_m, montant_out, compte.compte)
            derogeables.extend(controle['derogeables'])
            warnings.extend(controle['warnings'])
            rules.append('Controle indemnites : plafond 40 000 Ar/point d\'eau/an et paiements forfaitaires pointes.')
        except Exception:
            # Un controle qu'on ne peut pas faire ne doit pas laisser passer la saisie en silence.
            derogeables.append('Controle des indemnites indisponible : validation par le directeur requise.')

    lignes_articles, art_errors, art_warnings, art_rules = parse_articles(
        payload.get('articles'), user, compte.compte if compte else '', montant_out
    )
    errors.extend(art_errors)
    warnings.extend(art_warnings)
    rules.extend(art_rules)
    detail_suggere = composer_detail(lignes_articles)
    if not detail and detail_suggere:
        detail = detail_suggere
        rules.append('Detail auto-rempli depuis les articles hors stock (RAL = reste a livrer).')
    if len(detail) > DETAIL_MAX:
        errors.append(f'Detail trop long ({len(detail)} caracteres, maximum {DETAIL_MAX}).')

    normalized = {
        'articles': lignes_articles,
        'base': base,
        'journal': journal,
        'compte': compte,
        'compte_code': (compte.compte if compte else ''),
        'date_m': date_m,
        'date_rec': date_rec,
        'description': description,
        'montant_in': montant_in.quantize(Decimal('0.01')) if montant_in is not None else Decimal('0.00'),
        'montant_out': montant_out.quantize(Decimal('0.01')) if montant_out is not None else Decimal('0.00'),
        'pers': pers,
        'detail': detail,
        'info': info,
        'fin': fin,
        'activ': activ,
        'prog': prog,
        'fournisseur': fournisseur,
        'indemnite_ouvrage': indemnite_ouvrage,
        'indemnite_point_eau': indemnite_point_eau,
        'indemnite_nom_abonne': indemnite_nom_abonne,
        'indemnite_type': indemnite_type,
    }

    return {
        'valid': len(errors) == 0 and len(derogeables) == 0,
        'errors': errors,
        'derogeables': derogeables,
        'peut_deroger': can_override_saisie_controls(user),
        'warnings': warnings,
        'rules': rules,
        'detail_suggere': detail_suggere,
        'normalized': normalized,
    }


def _derogation_accordee(validation, payload):
    """
    Vrai si la saisie n'est bloquee que par des controles derogeables, que l'utilisateur peut les lever
    (Directeur / Responsable operationnel) et qu'il a motive sa decision.
    """
    motif = (payload.get('derogation_motif') or '').strip()
    return bool(
        not validation['errors']
        and validation['derogeables']
        and validation['peut_deroger']
        and len(motif) >= DEROGATION_MOTIF_MIN
    )


@login_required
def saisie_comptable_workflow(request):
    """Page principale du workflow de saisie comptable."""
    bases_qs = _get_scoped_bases_queryset(request.user).order_by('nom_base')
    _assurer_journaux_pers(request.user)
    journaux_qs = _get_scoped_journaux_queryset(request.user).order_by('base__nom_base', 'nom_journal')
    comptes_qs = _get_scoped_comptes_queryset(request.user).exclude(
        compte__in=COMPTES_EXPORTES_TRANSACTION_TEMPORAIRE
    ).order_by('compte', 'nom_compte')
    ouvrages_qs = _get_scoped_ouvrages_queryset(request.user)
    # Ne pas paginer ici : l'autocompletion doit proposer tous les fournisseurs.
    fournisseurs_qs = Fournisseur.objects.order_by('nom_fournisseur').only('idxls', 'nom_fournisseur')

    charte_labels = dict(Compte.CHARTE_CHOICES)

    bases_data = [
        {
            'id': str(base.id),
            'nom': base.nom_base,
            'prog_diamex': base.prog_diamex or '',
            'volet': base.volet or '',
            'activ_defaut': activ_par_defaut(base),
        }
        for base in bases_qs
    ]
    journaux_data = [
        {
            'id': str(journal.id),
            'nom': journal.nom_journal,
            'code': journal.code or '',
            'base_id': str(journal.base_id) if journal.base_id else '',
        }
        for journal in journaux_qs
        if not _journal_ferme(journal)
    ]
    comptes_data = [
        {
            'id': str(compte.id),
            'compte': compte.compte or '',
            'nom': compte.nom_compte or '',
            'fournisseur_obligatoire': bool(compte.fournisseur_obligatoire),
            'employe_obligatoire': bool(compte.employe_obligatoire),
            'necessite_ouvrage': bool(compte.necessite_ouvrage),
            'financement': compte.financement or '',
            'charte_verification': compte.charte_verification or '',
            'charte_label': charte_labels.get(compte.charte_verification, ''),
        }
        for compte in comptes_qs
    ]
    ouvrages_data = []
    for ouvrage in ouvrages_qs:
        type_ouvrage = getattr(ouvrage, 'type_ouvrage', None)
        type_nom = getattr(type_ouvrage, 'nom_type_ouvrage', '') or ''
        ouvrages_data.append({
            'id': str(ouvrage.id),
            'nom': ouvrage.nom_ouvrage,
            'type': type_nom,
            'indemnite_type': type_indemnite_attendu_pour_ouvrage(ouvrage) or '',
        })
    fournisseurs_data = [
        {
            'idxls': fournisseur.idxls,
            'nom': fournisseur.nom_fournisseur,
            'label': (
                f"{fournisseur.idxls} - {fournisseur.nom_fournisseur}"
                if fournisseur.idxls is not None
                else fournisseur.nom_fournisseur
            ),
        }
        for fournisseur in fournisseurs_qs
    ]

    # PERS stocke le surnom dans les ecritures. Le nom complet et la base
    # restent visibles dans les suggestions pour distinguer les homonymes.
    employes_pers_data = []
    surnoms_vus = set()
    for employe in _get_scoped_employes_pour_pers(request.user):
        valeur = (employe.nom_affichage or employe.nom_employe or '').strip()
        cle = valeur.casefold()
        if not valeur or cle in surnoms_vus:
            continue
        surnoms_vus.add(cle)
        base_nom = getattr(getattr(employe, 'base', None), 'nom_base', '') or ''
        nom_complet = employe.nom_complet or employe.nom_employe or valeur
        employes_pers_data.append({
            'value': valeur,
            'label': f'{nom_complet} ({base_nom})' if base_nom else nom_complet,
        })

    # Base de l'employe connecte, pre-selectionnee si elle fait partie de celles qu'il peut utiliser.
    employe_base_id = str(getattr(_get_current_employe(request.user), 'base_id', '') or '')
    default_base_id = employe_base_id if any(item['id'] == employe_base_id for item in bases_data) else ''

    recent_entries = _get_scoped_saisie_queryset(request.user)[:25]
    recent_data = [_serialize_saisie(entry) for entry in recent_entries]
    workflow_app_mode = bool(getattr(request, 'is_accounting_workflow_subdomain', False))
    main_site_url = (getattr(settings, 'MAIN_SITE_URL', '') or '').rstrip('/')

    template_name = (
        'accounting/saisie_workflow_compta.html'
        if workflow_app_mode
        else 'accounting/saisie_workflow.html'
    )

    return render(request, template_name, {
        'title': 'Workflow Saisie Comptabilite',
        'today': timezone.now().date().isoformat(),
        'bases_json': json.dumps(bases_data),
        'journaux_json': json.dumps(journaux_data),
        'comptes_json': json.dumps(comptes_data),
        'ouvrages_json': json.dumps(ouvrages_data),
        'fournisseurs_json': json.dumps(fournisseurs_data),
        'valeurs_fin': VALEURS_FIN,
        'valeurs_activ': VALEURS_ACTIV,
        'bases_diamex_export': _bases_diamex_export(request.user),
        'employes_pers_json': json.dumps(employes_pers_data, ensure_ascii=False),
        'recent_entries_json': json.dumps(recent_data),
        'workflow_app_mode': workflow_app_mode,
        'peut_deroger': can_override_saisie_controls(request.user),
        'default_base_id': default_base_id,
        'main_entries_url': f'{main_site_url}/comptabilite/entries/' if main_site_url else '',
        'main_verification_url': f'{main_site_url}/comptabilite/verification-unifiee/' if main_site_url else '',
    })


@login_required
@require_http_methods(["POST"])
def api_saisie_comptable_validate(request):
    """Valide une saisie sans enregistrement."""
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Payload JSON invalide.'}, status=400)

    validation = _validate_saisie_payload(payload, request.user)
    return JsonResponse({
        'success': True,
        'valid': validation['valid'],
        'errors': validation['errors'],
        'derogeables': validation['derogeables'],
        'peut_deroger': validation['peut_deroger'],
        'warnings': validation['warnings'],
        'rules': validation['rules'],
        'detail_suggere': validation['detail_suggere'],
    })


@login_required
@require_http_methods(["POST"])
def api_saisie_comptable_save(request):
    """Valide puis enregistre la saisie dans la table dediee."""
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Payload JSON invalide.'}, status=400)

    mode = (payload.get('mode') or 'brouillon').strip().lower()
    validation = _validate_saisie_payload(payload, request.user)

    derogation = _derogation_accordee(validation, payload)

    if mode == 'valider' and not validation['valid'] and not derogation:
        if validation['errors']:
            message = 'Validation echouee. Corriger les erreurs avant validation.'
        elif not validation['peut_deroger']:
            message = ('Controle metier non respecte : seule une validation par le Directeur ou le Responsable '
                       'operationnel est possible. Enregistrer en brouillon pour la lui transmettre.')
        else:
            message = (f'Controle metier non respecte : saisir le motif de la derogation '
                       f'(au moins {DEROGATION_MOTIF_MIN} caracteres) pour valider malgre tout.')
        return JsonResponse({
            'success': False,
            'error': message,
            'valid': False,
            'errors': validation['errors'],
            'derogeables': validation['derogeables'],
            'peut_deroger': validation['peut_deroger'],
            'warnings': validation['warnings'],
            'rules': validation['rules'],
        }, status=400)

    normalized = validation['normalized']
    persistence_errors = list(validation['errors'])

    # Meme en brouillon, la table impose ces champs non nuls.
    if not normalized.get('base'):
        persistence_errors.append('Base obligatoire pour enregistrer la ligne.')
    if not normalized.get('journal'):
        persistence_errors.append('Journal obligatoire pour enregistrer la ligne.')
    if not normalized.get('compte'):
        persistence_errors.append('Compte cat obligatoire pour enregistrer la ligne.')
    if not normalized.get('date_m'):
        persistence_errors.append('Date mouvement obligatoire pour enregistrer la ligne.')
    if not normalized.get('description'):
        persistence_errors.append('Description obligatoire pour enregistrer la ligne.')

    if persistence_errors:
        deduped_errors = list(dict.fromkeys(persistence_errors))
        return JsonResponse({
            'success': False,
            'error': 'Champs obligatoires manquants pour enregistrer.',
            'valid': False,
            'errors': deduped_errors,
            'warnings': validation['warnings'],
            'rules': validation['rules'],
        }, status=400)

    statut = 'brouillon'
    conforme = validation['valid']
    validated_at = None
    validated_by = None
    created_by = _get_current_employe(request.user)
    warnings = list(validation['warnings'])
    rules = list(validation['rules'])

    # Sans article, une validation directe ne cree plus de ligne SaisieComptable
    # validee : elle alimente uniquement la table de la page d'export Access.
    # Les articles conservent leur traitement stock dans le bloc suivant.
    motif = (payload.get('derogation_motif') or '').strip()
    transaction_temporaire = None
    if mode == 'valider' and (validation['valid'] or derogation) and not normalized.get('articles'):
        if derogation:
            get_username = getattr(request.user, 'get_username', lambda: '')
            auteur = getattr(created_by, 'nom_affichage', '') or get_username()
            rules.append(f'Derogation accordee par {auteur} : {motif}')
        try:
            with transaction.atomic():
                _preparer_indemnite(normalized, rules)
                transaction_temporaire = _creer_transaction_temporaire(
                    normalized,
                    created_by,
                    created_by,
                    validation=validation,
                    derogation_motif=motif if derogation else '',
                )
        except Exception as exc:
            return JsonResponse({'success': False, 'error': str(exc)}, status=400)

        return JsonResponse({
            'success': True,
            'message': (
                'Saisie validee par derogation et exportee vers DiameX Temporaires.'
                if derogation else 'Ligne validee et exportee vers DiameX Temporaires.'
            ),
            'transaction': _serializer_transaction_temporaire(transaction_temporaire),
            'valid': validation['valid'],
            'errors': validation['errors'],
            'derogeables': validation['derogeables'],
            'peut_deroger': validation['peut_deroger'],
            'warnings': warnings,
            'rules': rules,
        })

    if mode == 'valider' and (validation['valid'] or derogation):
        # Cas particulier des articles : conserver la traçabilité et les effets
        # de stock, puis ajouter aussi la ligne a DiameXTemporaire.
        statut = 'valide'
        validated_at = timezone.now()
        validated_by = created_by
        if derogation:
            get_username = getattr(request.user, 'get_username', lambda: '')
            auteur = getattr(created_by, 'nom_affichage', '') or get_username()
            rules.append(f'Derogation accordee par {auteur} : {motif}')
    elif not validation['valid']:
        statut = 'a_corriger'

    with transaction.atomic():
        try:
            _preparer_indemnite(normalized, rules)
        except Exception as exc:
            return JsonResponse({'success': False, 'error': str(exc)}, status=400)

        entry = SaisieComptable.objects.create(
            base=normalized['base'],
            journal=normalized['journal'],
            compte=normalized['compte'],
            compte_code=normalized['compte_code'],
            date_m=normalized['date_m'],
            date_rec=normalized['date_rec'],
            description=normalized['description'],
            montant_in=normalized['montant_in'],
            montant_out=normalized['montant_out'],
            pers=normalized['pers'],
            detail=normalized['detail'],
            info=normalized['info'],
            fin=normalized['fin'],
            activ=normalized['activ'],
            prog=normalized['prog'],
            fournisseur=normalized['fournisseur'],
            statut=statut,
            conforme=conforme,
            erreurs_validation=validation['errors'] + validation['derogeables'],
            avertissements_validation=warnings,
            regles_appliquees=rules,
            created_by=created_by,
            validated_by=validated_by,
            validated_at=validated_at,
            source_saisie='workflow',
        )
        enregistrer_articles(entry, normalized.get('articles') or [])
        if statut == 'valide':
            appliquer_effets(entry)
            transaction_temporaire = _creer_transaction_temporaire(
                _donnees_depuis_saisie(entry),
                created_by,
                validated_by,
                source_saisie_id=entry.id,
                validation=validation,
                derogation_motif=motif if derogation else '',
            )

    return JsonResponse({
        'success': True,
        'message': (
            'Saisie validee, stock applique et exportee vers DiameX Temporaires.'
            if transaction_temporaire is not None else
            ('Saisie validee par derogation.' if derogation and statut == 'valide' else 'Saisie enregistree.')
        ),
        'entry': _serialize_saisie(entry),
        'transaction': (
            _serializer_transaction_temporaire(transaction_temporaire)
            if transaction_temporaire is not None else None
        ),
        'valid': validation['valid'],
        'errors': validation['errors'],
        'derogeables': validation['derogeables'],
        'peut_deroger': validation['peut_deroger'],
        'warnings': warnings,
        'rules': rules,
    })


def _payload_from_saisie(entry):
    """Recompose le payload de validation d'une saisie enregistree, pour la re-controler avec l'etat actuel."""
    return {
        'base_id': str(entry.base_id or ''),
        'journal_id': str(entry.journal_id or ''),
        'compte_id': str(entry.compte_id or ''),
        'date_m': entry.date_m.isoformat() if entry.date_m else '',
        'date_rec': entry.date_rec.isoformat() if entry.date_rec else '',
        'description': entry.description or '',
        'montant_in': str(entry.montant_in or 0),
        'montant_out': str(entry.montant_out or 0),
        'pers': entry.pers or '',
        'detail': entry.detail or '',
        'info': entry.info or '',
        'fin': entry.fin or '',
        'activ': entry.activ or '',
        'prog': entry.prog or '',
        'fournisseur': entry.fournisseur or '',
        'articles': [
            {
                'designation_id': str(a.designation_id),
                'mode': a.mode,
                'quantite': str(a.quantite),
                'quantite_recue': str(a.quantite_recue),
                'prix_unitaire': '' if a.prix_unitaire is None else str(a.prix_unitaire),
                'destination_type': a.destination_type,
                'destination_id': str(a.ouvrage_id or a.employe_id or a.vehicule_id or ''),
            }
            for a in entry.articles.all()
        ],
    }


@login_required
@require_http_methods(["GET"])
def api_saisie_comptable_pending(request):
    """
    Saisies en attente de la direction : enregistrees `a_corriger` et uniquement bloquees par des controles
    derogeables. Elles sont re-controlees a chaque appel : une saisie devenue conforme ou ayant une vraie erreur
    n'apparait plus ici.
    """
    if not can_override_saisie_controls(request.user):
        return JsonResponse({'success': False, 'error': 'Reserve au Directeur et au Responsable operationnel.'}, status=403)

    items = []
    for entry in _get_scoped_saisie_queryset(request.user).filter(statut='a_corriger')[:100]:
        validation = _validate_saisie_payload(_payload_from_saisie(entry), request.user)
        if validation['errors'] or not validation['derogeables']:
            continue
        items.append({**_serialize_saisie(entry), 'controles': validation['derogeables']})
    return JsonResponse({'success': True, 'entries': items})


@login_required
@require_http_methods(["POST"])
def api_saisie_comptable_approve(request):
    """Valide une saisie en attente malgre ses controles derogeables (Directeur / Responsable operationnel)."""
    if not can_override_saisie_controls(request.user):
        return JsonResponse({'success': False, 'error': 'Reserve au Directeur et au Responsable operationnel.'}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Payload JSON invalide.'}, status=400)

    entry = _get_scoped_saisie_queryset(request.user).filter(id=data.get('id'), statut='a_corriger').first()
    if entry is None:
        return JsonResponse({'success': False, 'error': 'Saisie introuvable ou deja traitee.'}, status=404)

    validation = _validate_saisie_payload(_payload_from_saisie(entry), request.user)
    if validation['errors']:
        return JsonResponse({
            'success': False,
            'error': 'La saisie contient des erreurs a corriger par son auteur : ' + ' '.join(validation['errors']),
        }, status=400)

    motif = (data.get('motif') or '').strip()
    rules = list(validation['rules'])
    employe = _get_current_employe(request.user)
    if validation['derogeables']:
        if len(motif) < DEROGATION_MOTIF_MIN:
            return JsonResponse({
                'success': False,
                'error': f'Saisir le motif de la derogation (au moins {DEROGATION_MOTIF_MIN} caracteres).',
            }, status=400)
        auteur = getattr(employe, 'nom_affichage', '') or request.user.get_username()
        rules.append(f'Derogation accordee par {auteur} : {motif}')

    # Les articles conservent leur traitement stock et leur trace. Les lignes
    # sans article sont supprimees de SaisieComptable apres leur export.
    had_articles = entry.articles.exists()
    with transaction.atomic():
        if had_articles:
            entry.statut = 'valide'
            entry.conforme = validation['valid']
            entry.validated_by = employe
            entry.validated_at = timezone.now()
            entry.erreurs_validation = validation['derogeables']
            entry.avertissements_validation = validation['warnings']
            entry.regles_appliquees = rules
            entry.save()
            appliquer_effets(entry)

        transaction_temporaire = _creer_transaction_temporaire(
            _donnees_depuis_saisie(entry),
            employe,
            employe,
            source_saisie_id=entry.id,
            validation=validation,
            derogation_motif=motif if validation['derogeables'] else '',
        )
        if not had_articles:
            entry.delete()

    return JsonResponse({
        'success': True,
        'message': 'Saisie validée et exportée vers DiameX Temporaires.',
        'entry': _serialize_saisie(entry) if had_articles else None,
        'transaction': _serializer_transaction_temporaire(transaction_temporaire),
    })


@login_required
@require_http_methods(["GET"])
def api_saisie_comptable_recent(request):
    """Retourne les dernieres saisies scopees de l'utilisateur."""
    try:
        limit = int(request.GET.get('limit', 25))
    except (TypeError, ValueError):
        limit = 25
    limit = max(5, min(limit, 100))

    entries = _get_scoped_saisie_queryset(request.user)[:limit]
    return JsonResponse({
        'success': True,
        'entries': [_serialize_saisie(entry) for entry in entries],
    })


def _bases_diamex_export(user):
    """Fichiers Access (DiameX) de l'employe connecte, pour l'export depuis la saisie."""
    from apps.employees.models import EmployeBaseDiameX
    employe = _get_current_employe(user)
    if employe is None:
        return []
    return [
        {'id': str(b.id), 'nom': b.base_diamex or '', 'chemin': b.chemin_base_diamex or ''}
        for b in EmployeBaseDiameX.objects.filter(employe=employe).order_by('base_diamex')
    ]


def _cle_base_prog(texte):
    """'EHA-Soakoja-Fenerive Est' -> 'fenerive' ; 'DiameX ... Soakoja Tana_valid...' sert de cible."""
    t = unicodedata.normalize('NFKD', texte or '').encode('ascii', 'ignore').decode().lower()
    t = t.split('soakoja-')[-1].strip()
    return t.split()[0] if t else ''


def _fichier_pour_prog(prog, bases):
    """Fichier DiameX (de la liste bases) dont le nom correspond au Prog de la ligne, sinon None."""
    cle = _cle_base_prog(prog)
    if not cle:
        return None
    for b in bases:
        nom = unicodedata.normalize('NFKD', b['nom']).encode('ascii', 'ignore').decode().lower()
        if re.search(r'(?<![a-z])' + re.escape(cle) + r'(?![a-z])', nom):
            return b['id']
    return None


def _temporaires_du_panneau():
    """Lignes temporaires encore a exporter, montrees dans le panneau de la saisie.

    Comme la page Transactions temporaires : sans les salaires / IRSA (page dediee),
    et seulement les lignes dont l'auteur est connu (les anciens exports de paie
    sans auteur n'ont rien a faire ici)."""
    return DiameXTemporaire.objects.filter(
        statut__in=('en_attente', 'valide'), created_by__isnull=False,
    ).exclude(
        Q(salaire__isnull=False) | Q(paiement_irsa__isnull=False)
        | Q(description__icontains='_Salaire_') | Q(description__icontains='_IRSA_')
    )


def _voit_toutes_temporaires(user):
    """Le directeur (et l'administrateur) voit les transactions temporaires de tous."""
    from apps.employees.permissions import is_directeur_poste
    return bool(getattr(user, 'is_superuser', False) or is_directeur_poste(user))


@login_required
@require_http_methods(["GET"])
def api_saisie_temporaires_apercu(request):
    """Apercu des transactions temporaires encore a exporter vers DiameX : les siennes,
    ou toutes pour le directeur. Les lignes deja exportees (statut exporte) et les
    rejetees n'y figurent plus."""
    try:
        limit = max(5, min(int(request.GET.get('limit', 20)), 100))
    except (TypeError, ValueError):
        limit = 20
    tous = _voit_toutes_temporaires(request.user)
    qs = _temporaires_du_panneau().select_related('created_by')
    if not tous:
        employe = _get_current_employe(request.user)
        if employe is None:
            return JsonResponse({'success': True, 'tous': False, 'lignes': [], 'a_exporter': 0,
                                 'total_in': 0, 'total_out': 0})
        qs = qs.filter(created_by=employe)
    # regroupement par auteur (utile au directeur), calcule avant le filtre d'auteur
    par_auteur = []
    for g in (qs.values('created_by_id', 'created_by__surnom', 'created_by__nom')
              .annotate(n=Count('id'), tin=Sum('montant_in'), tout=Sum('montant_out'),
                        dernier=Max('created_at'))
              .order_by('-n', '-dernier')):
        par_auteur.append({
            'id': str(g['created_by_id']) if g['created_by_id'] else 'aucun',
            'auteur': g['created_by__surnom'] or g['created_by__nom'] or '(inconnu)',
            'a_exporter': g['n'],
            'total_in': g['tin'] or 0,
            'total_out': g['tout'] or 0,
        })
    auteur_id = (request.GET.get('auteur') or '').strip()
    if tous and auteur_id:
        qs = qs.filter(created_by__isnull=True) if auteur_id == 'aucun' else qs.filter(created_by_id=auteur_id)
    agg = qs.aggregate(n=Count('id'), tin=Sum('montant_in'), tout=Sum('montant_out'))
    # lignes exportables depuis la saisie, rangees par fichier DiameX de l'utilisateur :
    # uniquement celles saisies ici (auteur connu), avec un compte, dont le Prog
    # correspond au fichier (une ligne de Tana ne part jamais dans le fichier de Vavatenina).
    bases = _bases_diamex_export(request.user)
    par_fichier = {b['id']: [] for b in bases}
    hors_fichier = 0
    for tid, prog in (qs.exclude(created_by__isnull=True).exclude(compte_code__isnull=True)
                      .exclude(compte_code='').order_by('created_at').values_list('id', 'prog')[:500]):
        fid = _fichier_pour_prog(prog, bases)
        if fid:
            par_fichier[fid].append(tid)
        else:
            hors_fichier += 1
    lignes = []
    for t in qs.order_by('-created_at', '-id')[:limit]:
        auteur = ''
        if t.created_by is not None:
            auteur = t.created_by.surnom or t.created_by.nom or ''
        created = timezone.localtime(t.created_at) if t.created_at else None
        lignes.append({
            'id': t.id,
            'date_m': t.date_m.isoformat() if t.date_m else '',
            'date_rec': t.date_rec.isoformat() if t.date_rec else '',
            'journal': t.journal_code or '',
            'compte': t.compte_code or '',
            'description': t.description or '',
            'montant_in': t.montant_in or 0,
            'montant_out': t.montant_out or 0,
            'statut': t.statut,
            'statut_label': t.get_statut_display(),
            'auteur': auteur,
            'cree_le': created.strftime('%d/%m %H:%M') if created else '',
        })
    return JsonResponse({
        'success': True,
        'tous': tous,
        'auteur': auteur_id if tous else '',
        'par_auteur': par_auteur,
        'par_fichier': par_fichier,
        'hors_fichier': hors_fichier,
        'lignes': lignes,
        'a_exporter': agg['n'] or 0,
        'total_in': agg['tin'] or 0,
        'total_out': agg['tout'] or 0,
    })


@login_required
@require_http_methods(["GET"])
def api_saisie_temporaires_detail(request):
    """Detail complet des lignes temporaires a exporter (controle avant l'export DiameX).
    Meme regle de visibilite que l'apercu : ses propres lignes, toutes pour le directeur."""
    ids = []
    for brut in (request.GET.get('ids') or '').split(','):
        brut = brut.strip()
        if brut.isdigit():
            ids.append(int(brut))
    ids = ids[:500]
    qs = _temporaires_du_panneau().select_related('created_by', 'fournisseur').filter(id__in=ids)
    if not _voit_toutes_temporaires(request.user):
        employe = _get_current_employe(request.user)
        if employe is None:
            return JsonResponse({'success': True, 'lignes': []})
        qs = qs.filter(created_by=employe)
    lignes = []
    for t in qs.order_by('date_m', 'created_at', 'id'):
        auteur = ''
        if t.created_by is not None:
            auteur = t.created_by.surnom or t.created_by.nom or ''
        # Access attend l'IDXLS du fournisseur (code Tiers), pas son nom
        from .views_export_access import _code_tiers_access_direct, _fournisseur_export_data
        f_data = _fournisseur_export_data(t)
        fournisseur_idxls = '' if f_data.get('code') in (None, '') else str(f_data['code'])
        fournisseur = (f_data.get('nom') or '').strip()
        if not fournisseur_idxls and _code_tiers_access_direct(f_data):
            # code Tiers propre a Access (SALMED...) : envoye tel quel
            fournisseur_idxls = _code_tiers_access_direct(f_data)
            fournisseur = 'code Tiers Access'
        lignes.append({
            'id': t.id,
            'date_m': t.date_m.isoformat() if t.date_m else '',
            'date_rec': t.date_rec.isoformat() if t.date_rec else '',
            'journal': t.journal_code or '',
            'compte': t.compte_code or '',
            'description': t.description or '',
            'montant_in': t.montant_in or 0,
            'montant_out': t.montant_out or 0,
            'pers': t.pers or '',
            'detail': t.detail or '',
            'info': t.info or '',
            'prog': t.prog or '',
            'activ': t.activ or '',
            'fin': t.fin or '',
            'fournisseur': fournisseur,
            'fournisseur_idxls': fournisseur_idxls,
            'statut_label': t.get_statut_display(),
            'auteur': auteur,
        })
    return JsonResponse({'success': True, 'lignes': lignes})


CHAMPS_MODIFIABLES_TEMPORAIRE = ('description', 'pers', 'detail', 'info', 'fin', 'activ')


@login_required
@require_http_methods(["POST"])
def api_saisie_temporaire_modifier(request, transaction_id):
    """Modifie une ligne temporaire depuis la fenetre « Lignes a exporter ».

    Meme visibilite que le panneau (ses lignes, toutes pour le directeur), lignes
    pas encore exportees seulement. Journal, compte et fournisseur ne changent pas
    ici (ils decident du fichier et du tiers) : rejeter la ligne et la ressaisir."""
    try:
        payload = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': 'Données invalides.'}, status=400)
    qs = _temporaires_du_panneau().filter(id=transaction_id)
    if not _voit_toutes_temporaires(request.user):
        employe = _get_current_employe(request.user)
        if employe is None:
            return JsonResponse({'success': False, 'error': 'Ligne introuvable.'}, status=404)
        qs = qs.filter(created_by=employe)
    t = qs.first()
    if t is None:
        return JsonResponse({'success': False, 'error': 'Ligne introuvable ou déjà exportée.'}, status=404)

    errors = []
    if 'date_rec' in payload:
        d = _parse_date(payload.get('date_rec'))
        if not d:
            errors.append('Date reçu invalide.')
        elif _erreur_annee(d):
            errors.append(_erreur_annee(d))
        else:
            t.date_rec = d
            t.date_m = d
    montants = {}
    for cle in ('montant_in', 'montant_out'):
        if cle in payload:
            v = _parse_decimal(payload.get(cle), default='0')
            if v is None or v < 0:
                errors.append('Montant invalide.')
            else:
                montants[cle] = v
    m_in = montants.get('montant_in', Decimal(str(t.montant_in or 0)))
    m_out = montants.get('montant_out', Decimal(str(t.montant_out or 0)))
    if m_in > 0 and m_out > 0:
        errors.append('Saisir soit un montant In soit un montant Out, pas les deux.')
    if m_in == 0 and m_out == 0:
        errors.append('Saisir un montant (In ou Out).')
    for champ in CHAMPS_MODIFIABLES_TEMPORAIRE:
        if champ in payload:
            setattr(t, champ, str(payload.get(champ) or '').strip())
    if not (t.description or '').strip():
        errors.append('Description obligatoire.')
    est_pers = any((c or '').upper().startswith('00PERS') for c in (t.journal_code, t.compte_code))
    if t.pers and not est_pers:
        t.pers = ''   # PERS reserve au journal ou au compte 00PERS
    if est_pers and not t.pers:
        errors.append('Personne (PERS) obligatoire pour le compte ou le journal 00PERS.')
    if errors:
        return JsonResponse({'success': False, 'error': ' '.join(dict.fromkeys(errors))}, status=400)
    t.montant_in = m_in
    t.montant_out = m_out
    t.save()
    return JsonResponse({'success': True, 'message': 'Ligne modifiée.'})


@login_required
@require_http_methods(["GET"])
def api_saisie_indemnites_points(request):
    """Points d'eau avec IDXLS d'un ouvrage pour la saisie guidee 621102."""
    ouvrage_id = str(request.GET.get('ouvrage_id') or '').strip()
    if not ouvrage_id:
        return JsonResponse({'success': False, 'error': 'Ouvrage requis.'}, status=400)

    ouvrages = _get_scoped_ouvrages_queryset(request.user)
    ouvrage = ouvrages.filter(id=ouvrage_id).first()
    if not ouvrage:
        return JsonResponse({'success': False, 'error': 'Ouvrage introuvable ou non autorise.'}, status=404)

    points = _get_scoped_points_eau_queryset(request.user, ouvrage.id)
    items = [
        {
            'id': str(point.id),
            'idxls': str(point.idxls),
            'nom': point.nomabonne or point.code_point_eau or '',
            'type_point_eau': point.type_point_eau.nom_type if point.type_point_eau else '',
            'ouvrage_id': str(ouvrage.id),
            'ouvrage_nom': ouvrage.nom_ouvrage,
            'label': f"{point.idxls} - {point.nomabonne or point.code_point_eau or 'Sans nom'}",
        }
        for point in points
    ]
    return JsonResponse({'success': True, 'points_eau': items, 'count': len(items)})


@login_required
@require_http_methods(["GET"])
def api_saisie_indemnites_controle(request):
    """Précontrôle immédiat d'une indemnité pour le point d'eau choisi."""
    point_id = str(
        request.GET.get('point_eau_id') or request.GET.get('indemnite_point_eau_id') or ''
    ).strip()
    if not point_id:
        return JsonResponse({'success': False, 'error': 'Point d\'eau requis.'}, status=400)

    point = _get_scoped_points_eau_queryset(request.user).filter(id=point_id).first()
    if not point:
        return JsonResponse(
            {'success': False, 'error': 'Point d\'eau introuvable ou non autorisé.'}, status=404)

    raw_date = str(request.GET.get('date_m') or '').strip()
    date_m = _parse_date(raw_date) if raw_date else timezone.localdate()
    if not date_m:
        return JsonResponse({'success': False, 'error': 'Date de mouvement invalide.'}, status=400)

    montant_out = _parse_decimal(request.GET.get('montant_out'), default='0')
    if montant_out is None or montant_out < 0:
        return JsonResponse({'success': False, 'error': 'Montant invalide.'}, status=400)

    nom_abonne = str(
        request.GET.get('indemnite_nom_abonne') or point.nomabonne or point.code_point_eau or ''
    ).strip()
    type_indemnite = str(
        request.GET.get('indemnite_type') or type_indemnite_par_defaut(point)
    ).strip().upper()
    if type_indemnite not in TYPES_INDEMNITE:
        return JsonResponse(
            {'success': False, 'error': 'Type d\'indemnité invalide : RBF ou PMH attendu.'}, status=400)
    attendu = type_indemnite_attendu_pour_ouvrage(point.ouvrage)
    if attendu and type_indemnite != attendu:
        return JsonResponse(
            {'success': False, 'error': f"Pour cet ouvrage, le type d'indemnité doit être {attendu}."},
            status=400,
        )

    try:
        result = apercu_indemnite_point(
            point, date_m, montant_out, nom_abonne=nom_abonne, type_indemnite=type_indemnite)
    except ValueError as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    except Exception as exc:
        return JsonResponse({'success': False, 'error': f'Contrôle indisponible : {exc}'}, status=500)

    # DjangoJSONEncoder convertit les Decimal en chaînes ; des nombres sont
    # plus pratiques pour les messages et les contrôles côté navigateur.
    details = {
        key: float(value) if isinstance(value, Decimal) else value
        for key, value in result['details'].items()
    }
    return JsonResponse({'success': True, **result, 'details': details})


@login_required
@require_http_methods(["POST"])
def api_saisie_indemnites_abonne(request):
    """Retrouve ou crée l'abonné/fournisseur et compose le libellé 621102."""
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Payload JSON invalide.'}, status=400)

    ouvrage_id = str(payload.get('indemnite_ouvrage_id') or '').strip()
    point_eau_id = str(payload.get('indemnite_point_eau_id') or '').strip()
    if not ouvrage_id or not point_eau_id:
        return JsonResponse({'success': False, 'error': 'Ouvrage et point d\'eau requis.'}, status=400)

    ouvrage = _get_scoped_ouvrages_queryset(request.user).filter(id=ouvrage_id).first()
    point_eau = _get_scoped_points_eau_queryset(request.user, ouvrage_id).filter(
        id=point_eau_id
    ).first()
    if not ouvrage or not point_eau or point_eau.ouvrage_id != ouvrage.id:
        return JsonResponse({'success': False, 'error': 'Ouvrage ou point d\'eau invalide.'}, status=404)

    nom_abonne = str(payload.get('indemnite_nom_abonne') or point_eau.nomabonne or '').strip()
    type_indemnite = str(payload.get('indemnite_type') or '').strip().upper()
    if not type_indemnite:
        type_indemnite = type_indemnite_par_defaut(point_eau)
    if not nom_abonne:
        return JsonResponse({'success': False, 'error': 'Le nom de l\'abonné est obligatoire.'}, status=400)
    if type_indemnite not in TYPES_INDEMNITE:
        return JsonResponse({'success': False, 'error': 'Type d\'indemnité invalide : RBF ou PMH.'}, status=400)
    attendu = type_indemnite_attendu_pour_ouvrage(ouvrage)
    if attendu and type_indemnite != attendu:
        return JsonResponse(
            {'success': False, 'error': f"Pour cet ouvrage, le type d'indemnité doit être {attendu}."},
            status=400,
        )

    try:
        with transaction.atomic():
            fournisseur, created = resoudre_ou_creer_fournisseur_abonne(nom_abonne, ouvrage)
            description = composer_libelle_indemnite(
                nom_abonne, type_indemnite, point_eau, ouvrage
            )
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)

    return JsonResponse({
        'success': True,
        'created': created,
        'fournisseur_id': str(fournisseur.id),
        'fournisseur_code': str(fournisseur.idxls),
        'fournisseur_nom': fournisseur.nom_fournisseur,
        'description': description,
    })


@login_required
@require_http_methods(["GET"])
def api_saisie_articles_designations(request):
    """Recherche de designations actives pour le detail des articles (autocompletion)."""
    from apps.planning.models import Designation

    terme = (request.GET.get('q') or '').strip()
    qs = Designation.objects.filter(actif=True)
    if terme:
        qs = qs.filter(nom__icontains=terme)
    items = [
        {
            'id': str(d.id),
            'nom': d.nom,
            'unite': d.unite or '',
            'prix_unitaire': float(d.prix_unitaire) if d.prix_unitaire is not None else None,
            'date_prix': d.date_prix.isoformat() if d.date_prix else '',
        }
        for d in qs.order_by('nom')[:30]
    ]
    return JsonResponse({'success': True, 'designations': items})


@login_required
@require_http_methods(["GET"])
def api_saisie_articles_destinations(request):
    """Recherche d'ouvrages / employes / vehicules pour les articles livres hors stock."""
    from apps.core.views_ouvrage_interventions import _accessible_ouvrages
    from apps.employees.models import Employe
    from apps.inventory.models import Vehicule
    from django.db.models import Q

    dest_type = (request.GET.get('type') or '').strip()
    terme = (request.GET.get('q') or '').strip()
    items = []
    if dest_type == 'ouvrage':
        qs = _accessible_ouvrages(request.user, include_other_bases=True)
        if terme:
            qs = qs.filter(nom_ouvrage__icontains=terme)
        items = [{'id': str(o.id), 'label': o.nom_ouvrage} for o in qs.distinct().order_by('nom_ouvrage')[:30]]
    elif dest_type == 'employe':
        qs = Employe.objects.all()
        organisation_id = _get_user_organisation_id(request.user)
        if organisation_id:
            qs = qs.filter(base__organisation_id=organisation_id)
        elif not getattr(request.user, 'is_superuser', False):
            qs = qs.none()
        if terme:
            qs = qs.filter(Q(nom__icontains=terme) | Q(prenom__icontains=terme) | Q(surnom__icontains=terme))
        items = [
            {'id': str(e.id), 'label': e.nom_affichage}
            for e in qs.order_by('nom')[:30]
        ]
    elif dest_type == 'vehicule':
        qs = Vehicule.objects.all()
        if terme:
            qs = qs.filter(Q(immatriculation__icontains=terme) | Q(marque__icontains=terme) | Q(modele__icontains=terme))
        items = [
            {'id': str(v.id), 'label': f'{v.immatriculation} - {v.marque} {v.modele}'}
            for v in qs.order_by('immatriculation')[:30]
        ]
    return JsonResponse({'success': True, 'items': items})
