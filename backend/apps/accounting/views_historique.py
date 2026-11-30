"""
Page de consultation de la compta d'avant 2025 (EcritureHistorique, partie double).

Lecture seule : les écritures viennent de `importer_compta_historique`. Aucune écriture
dans BaseDiameX, donc aucun effet sur les soldes actuels.
"""
import csv
import io
import json
import os
import tempfile
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.core.management import call_command
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.employees.permissions import has_admin_compta_access, is_directeur_poste
from apps.organization.models import Ouvrage

from .models_historique import EcritureHistorique

PAR_PAGE = 100
EXPORT_MAX = 50000


def _autorise(user):
    return bool(user.is_superuser or has_admin_compta_access(user))


def _peut_modifier(user):
    """Corriger une écriture : même règle que la correction de libellé de la page BP."""
    return bool(user.is_superuser or is_directeur_poste(user))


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
        'peut_modifier': _peut_modifier(request.user),
    })


def _entier_ou_none(valeur, nom):
    """Entier positif, ou None si vide. Lève ValueError avec un message lisible sinon."""
    if valeur is None or str(valeur).strip() == '':
        return None
    texte = str(valeur).strip()
    if not texte.isdigit() or len(texte) > 9 or int(texte) <= 0:
        raise ValueError(f"{nom} : un nombre entier positif est attendu.")
    return int(texte)


def serialiser_ecriture(ecriture):
    """Ce que les écrans affichent d'une écriture après correction."""
    _rattacher_points_eau([ecriture])
    pe = ecriture.point_eau
    return {
        'id': str(ecriture.id),
        'libelle': ecriture.libelle,
        'numero_ouvrage': ecriture.ancien_numero_ouvrage,
        'numero_pdo': ecriture.ancien_numero_pdo,
        'ouvrage': ecriture.ouvrage.nom_ouvrage if ecriture.ouvrage else '',
        'point_eau': f"{pe.idxls} · {pe.nomabonne or '-'}" if pe else '',
        'modifie_le': ecriture.modifie_le.isoformat() if ecriture.modifie_le else None,
        'modifie_par': ecriture.modifie_par,
    }


@login_required
@require_http_methods(['POST'])
def modifier_ecriture_historique(request, ecriture_id):
    """Corrige le libellé, le N° ouvrage (IDXLS) et le N° pdo (IDXLS du point d'eau) d'une ligne.

    Les valeurs d'origine sont gardées à la première correction (`valeurs_origine`) et la
    correction est tracée (qui, quand). L'ouvrage Hydria est re-rattaché par `Ouvrage.idxlsx`
    quand le N° ouvrage change. Une réimportation du fichier ne remplace jamais une ligne
    déjà présente : la correction est conservée.
    """
    from apps.organization.models import Ouvrage

    if not _peut_modifier(request.user):
        return JsonResponse({'success': False, 'error': "Réservé aux directeurs de poste et superusers."}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Requête invalide'}, status=400)
    ecriture = EcritureHistorique.objects.select_related('ouvrage').filter(pk=ecriture_id).first()
    if ecriture is None:
        return JsonResponse({'success': False, 'error': 'Écriture introuvable'}, status=404)

    libelle = str(data.get('libelle', '')).strip()
    if not libelle:
        return JsonResponse({'success': False, 'error': 'Le libellé ne peut pas être vide'}, status=400)
    if len(libelle) > 500:
        return JsonResponse({'success': False, 'error': 'Libellé trop long (500 caractères maximum)'}, status=400)
    try:
        numero_ouvrage = _entier_ou_none(data.get('numero_ouvrage'), 'N° ouvrage')
        numero_pdo = _entier_ou_none(data.get('numero_pdo'), 'N° pdo')
    except ValueError as erreur:
        return JsonResponse({'success': False, 'error': str(erreur)}, status=400)

    if (libelle == ecriture.libelle and numero_ouvrage == ecriture.ancien_numero_ouvrage
            and numero_pdo == ecriture.ancien_numero_pdo):
        return JsonResponse({'success': False, 'error': 'Aucune modification'}, status=400)

    if ecriture.valeurs_origine is None:
        ecriture.valeurs_origine = {
            'libelle': ecriture.libelle,
            'ancien_numero_ouvrage': ecriture.ancien_numero_ouvrage,
            'ancien_numero_pdo': ecriture.ancien_numero_pdo,
            'ouvrage_id': str(ecriture.ouvrage_id) if ecriture.ouvrage_id else None,
        }
    avertissement = ''
    if numero_ouvrage != ecriture.ancien_numero_ouvrage:
        if numero_ouvrage is None:
            ecriture.ouvrage = None
        else:
            trouves = list(Ouvrage.objects.filter(idxlsx=numero_ouvrage)[:2])
            ecriture.ouvrage = trouves[0] if len(trouves) == 1 else None
            if len(trouves) != 1:
                avertissement = ("Aucun ouvrage Hydria avec cet IDXLS." if not trouves
                                 else "Plusieurs ouvrages Hydria ont cet IDXLS : ouvrage non rattaché.")
    ecriture.libelle = libelle
    ecriture.ancien_numero_ouvrage = numero_ouvrage
    ecriture.ancien_numero_pdo = numero_pdo
    ecriture.modifie_le = timezone.now()
    ecriture.modifie_par = request.user.get_username()[:150]
    ecriture.save(update_fields=['libelle', 'ancien_numero_ouvrage', 'ancien_numero_pdo', 'ouvrage',
                                 'valeurs_origine', 'modifie_le', 'modifie_par'])
    return JsonResponse({
        'success': True,
        'message': 'Écriture corrigée dans Hydria',
        'avertissement': avertissement,
        'ligne': serialiser_ecriture(ecriture),
    })


@login_required
@require_http_methods(['POST'])
def reimporter_classeur_historique(request):
    """Réimporte un classeur transmis par l'agent local avec la session Django courante."""
    if not _peut_modifier(request.user):
        return JsonResponse({'success': False, 'error': 'Réservé aux directeurs de poste et superusers.'}, status=403)
    fichier = request.FILES.get('fichier')
    if not fichier:
        return JsonResponse({'success': False, 'error': 'Aucun classeur reçu.'}, status=400)
    nom = os.path.basename(fichier.name or '')
    extension = os.path.splitext(nom)[1].lower()
    if extension not in ('.xlsx', '.xlsm') or not nom or len(nom) > 255:
        return JsonResponse({'success': False, 'error': 'Seuls les classeurs .xlsx et .xlsm sont acceptés.'}, status=400)

    chemin_temp = sortie_temp = None
    try:
        with tempfile.NamedTemporaryFile(suffix=extension, delete=False) as cible:
            chemin_temp = cible.name
            for chunk in fichier.chunks():
                cible.write(chunk)
        with tempfile.NamedTemporaryFile(suffix='.csv', delete=False) as cible_csv:
            sortie_temp = cible_csv.name
        sortie = io.StringIO()
        aliases = []
        if nom == 'Archivage compta Soakoja Juillet 2019 - Decembre 2024.xlsm':
            aliases.append('Archivage_compta_Soakoja_Juillet2019_Decembre2024.xlsm')
        elif nom == 'Archivage compta Soakoja Juillet 2019 - Decembre 2024.xlsx':
            aliases.extend([
                'Archivage compta Soakoja Juillet 2019 - Decembre 2024.xlsm',
                'Archivage_compta_Soakoja_Juillet2019_Decembre2024.xlsm',
            ])
        alias_args = [arg for alias in aliases for arg in ('--source-alias', alias)]
        call_command(
            'importer_compta_historique', chemin_temp, '--ecrire',
            '--nom-source', nom, '--sortie', sortie_temp, *alias_args, stdout=sortie,
        )
        return JsonResponse({'success': True, 'fichier': nom, 'rapport': sortie.getvalue()[-3000:]})
    except Exception as erreur:
        return JsonResponse({'success': False, 'error': str(erreur)[:1000]}, status=400)
    finally:
        for chemin in (chemin_temp, sortie_temp):
            if chemin and os.path.exists(chemin):
                try:
                    os.remove(chemin)
                except OSError:
                    pass
