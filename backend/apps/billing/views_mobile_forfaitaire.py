"""Workflow forfaitaire hors ligne pour l'application Android : facturation, encaissement, pointage DiameX.

Même principe que ``views_mobile_volume`` : un « pack » par ouvrage (points d'eau, factures, écritures DiameX 748411)
téléchargé pour le hors ligne, puis des opérations mises en file d'attente et rejouées à la synchronisation. Chaque
opération est atomique, cloisonnée par périmètre, contrôlée par version et idempotente (reçu par ``local_uuid``).
Les règles métier sont celles des pages web (``views_paiement_forfaitaire`` / ``views_encaissement_forfaitaire``).
"""
import hashlib
import json
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
from apps.accounting.models import BaseDiameX
from apps.accounting.views_verification_ouvrages import diviser_paiement_volume_multi
from apps.billing.types_abonne import libelle_abonne
from apps.core.views_mobile_auth import mobile_auth_required
from apps.employees.permissions import can_manage_forfaitaire_factures
from apps.organization.models import Ouvrage
from apps.planning.models import Designation, PlanningDetail

from .models import MobileVolumeOperation, PaiementForfaitaire, PointEau
from .views_encaissement_forfaitaire import (
    COMPTE_FORFAIT, NON_POINTE_Q, _creer_ligne_diamex, _paiements_accessibles,
)
from .views_mobile_volume import available_journals, organisation_print_data
from .views_paiement_forfaitaire import (
    _calc_date_fin_validite, _calc_duree_mois, _get_allowed_ouvrage_ids,
    _get_forfaitaire_points_for_ouvrage, _get_or_create_forfaitaire_planning, _liens_detail,
    _mark_forfaitaire_planning_validated,
)

MAX_ITEMS = 300
DIAMEX_HISTORY_DAYS = 800


class Conflict(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Conflict(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                     separators=(',', ':')).encode()).hexdigest()


def _text_date(value):
    return value.strftime('%Y-%m-%d') if value else ''


def paiement_data(paiement):
    """Facture forfaitaire telle que la voit l'application ; ``version`` détecte un changement côté serveur."""
    point = paiement.point_eau
    data = {
        'id': str(paiement.pk),
        'point_id': str(paiement.point_eau_id),
        'idxls': str(getattr(point, 'idxls', '') or ''),
        'abonne': getattr(point, 'nomabonne', '') or getattr(point, 'code_point_eau', '') or '',
        'type_abonne_label': libelle_abonne(getattr(point, 'typeabonne', None)),
        'ouvrage_id': str(point.ouvrage_id) if point and point.ouvrage_id else '',
        'date_facture': _text_date(paiement.date_facture),
        'quantite': int(paiement.quantite or 0),
        'prix_unitaire': format(Decimal(paiement.prix_unitaire or 0).quantize(Decimal('0.01')), 'f'),
        'montant': format(Decimal(paiement.montant or 0).quantize(Decimal('0.01')), 'f'),
        'duree_mois': paiement.duree_mois,
        'date_fin_validite': _text_date(paiement.date_fin_validite),
        'encaisse': paiement.date_encaissement is not None,
        'date_encaissement': _text_date(paiement.date_encaissement),
        'pointe': paiement.est_pointe_complet,
        'numero_diamex': paiement.numeroDiameX or '',
        'base_diamex': paiement.baseDiameX or '',
    }
    data['version'] = digest({key: data[key] for key in ('id', 'quantite', 'montant', 'date_facture')})
    return data


def diamex_segments(entry):
    """Montant de l'écriture 748411 par ouvrage (id texte), d'après sa description (paiements multi-segments inclus)."""
    segments = diviser_paiement_volume_multi(
        entry.description, entry.compte_code, entry.montant_in or 0
    ) if ';' in (entry.description or '') else []
    if not segments:
        segments = [{'extraction': extraire_ouvrage_et_mois_generique(
            entry.description or '', entry.compte_code), 'montant': entry.montant_in or 0}]
    grouped = {}
    for segment in segments:
        ouvrage = (segment.get('extraction') or {}).get('ouvrage_obj')
        if ouvrage:
            key = str(ouvrage.pk)
            grouped[key] = grouped.get(key, Decimal('0')) + Decimal(str(segment['montant']))
    return grouped


def _allowed_ouvrages(user):
    return Ouvrage.objects.filter(id__in=_get_allowed_ouvrage_ids(user)).order_by('nom_ouvrage')


@mobile_auth_required
@require_GET
def bootstrap(request):
    """Sans ``ouvrage_id`` : liste des ouvrages forfaitaires autorisés. Avec : pack complet de l'ouvrage."""
    ouvrages = _allowed_ouvrages(request.user)
    ouvrage_id = request.GET.get('ouvrage_id')
    if not ouvrage_id:
        return JsonResponse({'success': True, 'ouvrages': [
            {'id': str(o.pk), 'nom': o.nom_ouvrage} for o in ouvrages]})
    try:
        ouvrage_id = str(uuid.UUID(ouvrage_id))
        annee = int(request.GET.get('annee') or timezone.localdate().year)
    except (ValueError, TypeError):
        return JsonResponse({'success': False, 'error': 'Ouvrage ou année invalide'}, status=400)
    ouvrage = ouvrages.filter(pk=ouvrage_id).first()
    if not ouvrage:
        return JsonResponse({'success': False, 'error': 'Ouvrage non autorisé'}, status=403)

    points = _get_forfaitaire_points_for_ouvrage(ouvrage, [ouvrage.pk])
    point_rows = {str(p.pk): p for p in PointEau.objects.filter(pk__in=[row['id'] for row in points])}
    for row in points:
        point = point_rows.get(row['id'])
        row['type_abonne_label'] = libelle_abonne(getattr(point, 'typeabonne', None)) if point else ''
        row['saisonnier'] = bool(ouvrage.saisonnier)

    # Factures de l'année (et de la précédente), plus toutes celles pas encore pointées : ce sont celles
    # que l'agent peut encore encaisser ou pointer.
    base = _paiements_accessibles(request.user).filter(point_eau__ouvrage_id=ouvrage_id)
    seen, rows = set(), []
    for queryset in (base.filter(date_facture__year__in=[annee - 1, annee]), base.filter(NON_POINTE_Q)):
        for paiement in queryset.select_related('point_eau'):
            if paiement.pk not in seen:
                seen.add(paiement.pk)
                rows.append(paiement)
    rows.sort(key=lambda p: (p.date_facture, p.created_at))

    pointed_keys = {(p.numeroDiameX, p.baseDiameX) for p in rows if p.est_pointe_complet}
    depuis = timezone.localdate() - timedelta(days=DIAMEX_HISTORY_DAYS)
    entries = []
    for entry in BaseDiameX.objects.filter(compte_code=COMPTE_FORFAIT, date_rec__gte=depuis).iterator(chunk_size=500):
        amount = diamex_segments(entry).get(ouvrage_id)
        if amount is None or amount <= 0 or entry.id_access is None or not entry.prog:
            continue
        entries.append({
            'id': str(entry.pk), 'numero': str(entry.id_access), 'base': entry.prog,
            'montant': str(amount), 'date': str(entry.date_rec or ''),
            'pointee': (str(entry.id_access), entry.prog) in pointed_keys,
            'description': entry.description or '',
        })
    return JsonResponse({
        'success': True, 'ouvrage_id': ouvrage_id, 'ouvrage_nom': ouvrage.nom_ouvrage, 'annee': annee,
        'generated_at': timezone.now().isoformat(),
        'points': points, 'paiements': [paiement_data(p) for p in rows], 'diamex': entries,
        'journaux': available_journals(request.user),
        'peut_facturer': can_manage_forfaitaire_factures(request.user),
        'impression': {'organisation': organisation_print_data(request)},
    })


def _invoice(request, payload, allowed):
    require(can_manage_forfaitaire_factures(request.user),
            "Vous n'avez pas l'autorisation de créer des factures forfaitaires.")
    items = payload['items']
    employe = getattr(request.user, 'employe', None)
    designation = (Designation.objects.filter(actif=True, nom__iexact='Paiement forfaitaire').first()
                   or Designation.objects.filter(actif=True, nom__icontains='Paiement forfaitaire').first())
    created = []
    for item in items:
        point = PointEau.objects.select_related('ouvrage').filter(
            pk=item['point_id'], ouvrage_id__in=allowed).first()
        require(point is not None, "Point d'eau introuvable ou non autorisé")
        quantite = int(item['quantite'])
        require(quantite > 0, 'La quantité doit être strictement positive')
        prix = Decimal(str(point.tarifforfaitaire or 0))
        require(prix > 0, f"Tarif forfaitaire absent sur {point.nomabonne or point.code_point_eau}")
        date_facture = date.fromisoformat(item['date_facture'])
        require(date_facture <= timezone.localdate() + timedelta(days=1), 'Date de facture future interdite')
        require(not PaiementForfaitaire.objects.filter(point_eau=point, date_facture=date_facture).exists(),
                f"Conflit : une facture existe déjà le {date_facture:%d/%m/%Y} pour {point.nomabonne or point.code_point_eau}")
        montant = prix * quantite
        fin = _calc_date_fin_validite(date_facture, _calc_duree_mois(montant, point.tarifforfaitaire, quantite))
        try:
            planning, _ = _get_or_create_forfaitaire_planning(point_eau=point, date_facture=date_facture, employe=employe)
        except ValueError as exc:
            raise Conflict(str(exc))
        _mark_forfaitaire_planning_validated(planning)
        if designation:
            PlanningDetail.objects.create(**_liens_detail(planning), designation=designation, quantity=float(quantite),
                                          pu=prix, montant=montant, point_eau=point)
        created.append(PaiementForfaitaire.objects.create(
            point_eau=point, recouvrement=planning,
            date_facture=date_facture, quantite=quantite,
            prix_unitaire=prix, montant=montant, date_fin_validite=fin, paye=False))
    return created


def _check_versions(records, items):
    expected = {str(item['id']): item.get('version') for item in items}
    for record in records:
        require(paiement_data(record)['version'] == expected[str(record.pk)],
                'Conflit : la facture a changé sur le serveur. Actualisez puis recommencez.')


@csrf_exempt
@mobile_auth_required
@require_POST
def sync_operation(request):
    try:
        payload = json.loads(request.body)
        require(isinstance(payload, dict), 'Objet JSON attendu')
        operation_id = uuid.UUID(payload['local_uuid'])
        action = payload['action']
        require(action in ('invoice', 'collect', 'point'), 'Action inconnue')
        items = payload['items']
        require(isinstance(items, list) and 0 < len(items) <= MAX_ITEMS, f'Sélection invalide (1 à {MAX_ITEMS} lignes)')
        payload_hash = digest(payload)
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            receipt = MobileVolumeOperation.objects.filter(pk=operation_id).first()
            if receipt:
                require(receipt.user_id == request.user.pk and receipt.payload_hash == payload_hash,
                        'Identifiant déjà utilisé pour une autre opération')
                return JsonResponse(receipt.response)
            allowed = _get_allowed_ouvrage_ids(request.user)
            result = {'success': True, 'local_uuid': str(operation_id), 'action': action}
            if action == 'invoice':
                records = _invoice(request, payload, allowed)
            else:
                require(all(isinstance(i, dict) and isinstance(i.get('version'), str) for i in items),
                        'Version de facture manquante')
                ids = [str(uuid.UUID(i['id'])) for i in items]
                require(len(set(ids)) == len(ids), 'Factures en doublon')
                visible = list(_paiements_accessibles(request.user).filter(
                    pk__in=ids, point_eau__ouvrage_id__in=allowed).values_list('pk', flat=True))
                records = list(PaiementForfaitaire.objects.select_for_update(of=('self',)).select_related(
                    'point_eau', 'point_eau__ouvrage').filter(pk__in=visible).order_by('pk'))
                require(len(records) == len(ids), 'Facture introuvable ou non autorisée')
                _check_versions(records, items)
                ouvrages = {r.point_eau.ouvrage_id for r in records}
                require(len(ouvrages) == 1, 'Sélectionnez les factures d\'un seul ouvrage')
                total = sum((r.montant or Decimal('0') for r in records), Decimal('0'))
                require(total > 0, 'Le montant doit être positif')
                if action == 'collect':
                    payment_date = date.fromisoformat(payload['date'])
                    require(payment_date <= timezone.localdate(), 'Date future interdite')
                    employee = getattr(request.user, 'employe', None)
                    require(employee and employee.base, 'Employé et base requis pour encaisser')
                    journal_code = payload.get('journal_code', '00PERS')
                    require(journal_code in {j['code'] for j in available_journals(request.user)},
                            'Journal non autorisé pour cette base')
                    for record in records:
                        require(record.date_encaissement is None and not record.est_pointe_complet,
                                'Conflit : facture déjà encaissée ou pointée')
                        record.date_encaissement = payment_date
                        record.encaisse_par = employee
                        record.paye = True
                        record.date_paiement = record.date_paiement or payment_date
                        record.save(update_fields=['date_encaissement', 'encaisse_par', 'paye',
                                                   'date_paiement', 'updated_at'])
                    groupe = bool(payload.get('groupe', True))
                    lignes = ([_creer_ligne_diamex(records, payment_date, journal_code, employee, True)] if groupe
                              else [_creer_ligne_diamex([r], payment_date, journal_code, employee, False) for r in records])
                    result['diamex_temporaire_ids'] = [ligne.pk for ligne in lignes]
                else:
                    entry = BaseDiameX.objects.select_for_update().get(pk=int(payload['diamex_id']))
                    require(entry.compte_code == COMPTE_FORFAIT and entry.id_access is not None and entry.prog,
                            'Écriture DiameX invalide')
                    ouvrage_id = str(next(iter(ouvrages)))
                    segment = diamex_segments(entry).get(ouvrage_id)
                    require(segment is not None, 'Écriture hors de cet ouvrage')
                    for record in records:
                        require(not record.est_pointe_complet, 'Facture déjà pointée')
                    deja = sum((p.montant or Decimal('0')) for p in PaiementForfaitaire.objects.filter(
                        numeroDiameX=str(entry.id_access), baseDiameX=entry.prog,
                        point_eau__ouvrage_id=ouvrage_id))
                    require(total + deja == segment,
                            f'Montant différent : factures {total} Ar (déjà pointé {deja} Ar), écriture {segment} Ar')
                    for record in records:
                        record.numeroDiameX = str(entry.id_access)
                        record.baseDiameX = entry.prog
                        record.paye = True
                        record.date_paiement = record.date_paiement or timezone.localdate()
                        record.save(update_fields=['numeroDiameX', 'baseDiameX', 'paye', 'date_paiement', 'updated_at'])
            result['paiements'] = [paiement_data(r) for r in records]
            MobileVolumeOperation.objects.create(id=operation_id, user=request.user,
                                                 payload_hash=payload_hash, response=result)
            return JsonResponse(result)
    except Conflict as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=409)
    except (ValueError, TypeError, KeyError, BaseDiameX.DoesNotExist):
        return JsonResponse({'success': False, 'error': 'Données invalides ou écriture introuvable'}, status=400)
