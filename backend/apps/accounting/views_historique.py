"""
Page de consultation de la compta d'avant 2025 (EcritureHistorique, partie double).

Lecture seule : les écritures viennent de `importer_compta_historique`. Aucune écriture
dans BaseDiameX, donc aucun effet sur les soldes actuels.
"""
import csv
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from apps.employees.permissions import has_admin_compta_access
from apps.organization.models import Ouvrage

from .models_historique import EcritureHistorique

PAR_PAGE = 100
EXPORT_MAX = 50000


def _autorise(user):
    return bool(user.is_superuser or has_admin_compta_access(user))


def _parse_date(valeur):
    try:
        return date.fromisoformat((valeur or '').strip())
    except ValueError:
        return None


def _filtrer(params):
    """Applique les filtres GET et retourne (queryset, filtres normalisés)."""
    famille = params.get('famille', '')
    exercice = params.get('exercice', '')
    compte = (params.get('compte') or '').strip()
    ouvrage = params.get('ouvrage', '')
    q = (params.get('q') or '').strip()
    debut, fin = _parse_date(params.get('debut')), _parse_date(params.get('fin'))

    qs = EcritureHistorique.objects.all()
    if famille in dict(EcritureHistorique.FAMILLE_CHOICES):
        qs = qs.filter(famille=famille)
    else:
        famille = ''
    if exercice.isdigit():
        qs = qs.filter(exercice=int(exercice))
    else:
        exercice = ''
    if compte:
        qs = qs.filter(compte__startswith=compte)
    if ouvrage == 'aucun':
        qs = qs.filter(ouvrage__isnull=True)
    elif ouvrage:
        try:
            qs = qs.filter(ouvrage_id=ouvrage)
        except (ValueError, TypeError, ValidationError):
            ouvrage = ''
    if q:
        qs = qs.filter(
            Q(libelle__icontains=q) | Q(reste_libelle__icontains=q)
            | Q(client__icontains=q) | Q(nom_compte__icontains=q)
        )
    if debut:
        qs = qs.filter(date_ecriture__gte=debut)
    if fin:
        qs = qs.filter(date_ecriture__lte=fin)
    return qs, {
        'famille': famille, 'exercice': exercice, 'compte': compte, 'ouvrage': ouvrage,
        'q': q, 'debut': debut.isoformat() if debut else '', 'fin': fin.isoformat() if fin else '',
    }


def _rattacher_points_eau(ecritures):
    """Pose `e.point_eau` sur les écritures de recettes (7074xx volume, 748201-748203 BP).

    L'archive donne l'IDXLS de l'ouvrage (« N° ouvrage », déjà rattaché à `e.ouvrage`) et
    l'IDXLS du point d'eau (« N° pdo ») : le point d'eau est celui de cet ouvrage qui porte
    cet IDXLS. Pour la BP seuls les branchements sont candidats ; pour le volume, tous les
    types (kiosque, branchement…). Pas de rattachement si zéro ou plusieurs correspondances.
    """
    from apps.billing.models import PointEau

    candidates = [e for e in ecritures
                  if e.famille in (EcritureHistorique.FAMILLE_BP, EcritureHistorique.FAMILLE_VOLUME)
                  and e.ouvrage_id and e.ancien_numero_pdo is not None]
    for e in ecritures:
        e.point_eau = None
    trouves = {}
    for famille in (EcritureHistorique.FAMILLE_BP, EcritureHistorique.FAMILLE_VOLUME):
        lot = [e for e in candidates if e.famille == famille]
        if not lot:
            continue
        points = PointEau.objects.filter(
            ouvrage_id__in={e.ouvrage_id for e in lot},
            idxls__in={str(e.ancien_numero_pdo) for e in lot},
        ).only('id', 'ouvrage_id', 'idxls', 'nomabonne')
        if famille == EcritureHistorique.FAMILLE_BP:
            points = points.filter(type_point_eau__nom_type__iregex=r'^\s*Branchement\s*$')
        for pe in points:
            trouves.setdefault((famille, pe.ouvrage_id, str(pe.idxls).strip()), []).append(pe)
    for e in candidates:
        liste = trouves.get((e.famille, e.ouvrage_id, str(e.ancien_numero_pdo)), [])
        if len(liste) == 1:
            e.point_eau = liste[0]
    return ecritures


def _export_csv(qs):
    reponse = HttpResponse(content_type='text/csv; charset=utf-8')
    reponse['Content-Disposition'] = 'attachment; filename="compta_historique.csv"'
    reponse.write('﻿')
    w = csv.writer(reponse, delimiter=';')
    w.writerow(['Date', 'Piece', 'Compte', 'Nom du compte', 'Famille', 'Site', 'Libelle',
                'Reste libelle', 'Debit', 'Credit', 'Client', 'Ouvrage Hydria',
                'IDXLS ouvrage (archive)', 'IDXLS point d\'eau (archive)', 'Point d\'eau Hydria',
                'Mois facture'])
    ecritures = _rattacher_points_eau(list(qs.select_related('ouvrage')[:EXPORT_MAX]))
    for e in ecritures:
        w.writerow([
            e.date_ecriture.strftime('%d/%m/%Y'), e.numero_piece or '', e.compte, e.nom_compte,
            e.get_famille_display(), e.site, e.libelle, e.reste_libelle, e.debit, e.credit,
            e.client, e.ouvrage.nom_ouvrage if e.ouvrage else '', e.ancien_numero_ouvrage or '',
            e.ancien_numero_pdo or '', e.point_eau.nomabonne if e.point_eau else '',
            e.mois_facture.strftime('%m/%Y') if e.mois_facture else '',
        ])
    return reponse


@login_required
@require_http_methods(['GET'])
def historique_compta(request):
    if not _autorise(request.user):
        return HttpResponseForbidden("Accès réservé à la comptabilité.")

    qs, filtres = _filtrer(request.GET)
    if request.GET.get('format') == 'csv':
        return _export_csv(qs.order_by('date_ecriture', 'numero_piece', 'ligne_source'))

    totaux = qs.aggregate(lignes=Count('id'), debit=Sum('debit'), credit=Sum('credit'))
    debit, credit = totaux['debit'] or 0, totaux['credit'] or 0

    par_exercice = list(
        qs.values('exercice').annotate(lignes=Count('id'), debit=Sum('debit'), credit=Sum('credit'))
        .order_by('exercice')
    )
    for ligne in par_exercice:
        ligne['net'] = (ligne['credit'] or 0) - (ligne['debit'] or 0)

    page = Paginator(
        qs.select_related('ouvrage').order_by('-date_ecriture', 'numero_piece', 'ligne_source'),
        PAR_PAGE,
    ).get_page(request.GET.get('page'))

    page.object_list = _rattacher_points_eau(list(page.object_list))

    params = request.GET.copy()
    params.pop('page', None)
    params.pop('format', None)

    return render(request, 'accounting/historique_compta.html', {
        'page': page,
        'filtres': filtres,
        'nb_lignes': totaux['lignes'],
        'total_debit': debit,
        'total_credit': credit,
        'total_net': credit - debit,
        'par_exercice': par_exercice,
        'exercices': list(EcritureHistorique.objects.order_by('exercice')
                          .values_list('exercice', flat=True).distinct()),
        'familles': EcritureHistorique.FAMILLE_CHOICES,
        'ouvrages': Ouvrage.objects.filter(ecritures_historiques__isnull=False)
                    .order_by('nom_ouvrage').values('id', 'nom_ouvrage').distinct(),
        'querystring': params.urlencode(),
        'export_max': EXPORT_MAX,
    })
