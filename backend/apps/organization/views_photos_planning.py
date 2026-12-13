"""Import en lot de photos rattachees a des activites (tables metier, refonte du planning).

Arborescence attendue : [Base /] CR. Commune / Ouvrage / Activite / photos.
- L'ouvrage est retrouve par le resolveur existant (commune + nom approximatif).
- L'activite (= fiche de poste du planning) est retrouvee par le nom du dossier.
- Si une activite (ouvrage + fiche + jour de la 1re photo) existe, les photos s'y
  rattachent ; sinon elle est creee dans la table de sa fiche : journee de la 1re photo,
  employe = premier responsable de l'ouvrage, statut « termine ».
Les cles JSON gardent le nom « planning_id » (= id de l'activite, meme UUID).
"""
import base64
import json
import os
import uuid
from datetime import datetime

import pytz
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Length, Replace
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from apps.employees.models import EmployeOuvrages
from apps.employees.models_evaluation import FichePoste
from apps.employees.permissions import employe_required, filter_queryset_by_permissions
from apps.organization.models import Ouvrage
from apps.planning.models_activites import ActiviteRegistre
from apps.planning.services_absences import bornes_jour
from apps.planning.services_activites import table_pour_fiche
from apps.planning.services_lecture import MODELES, champ
from apps.planning.services_missions import MissionError, a_cible, creer_activite, objet_metier
from apps.planning.views_reparations_apis import _parse_planning_photo_payload

from .views import _construire_resolveur, _jetons_dossier, _score_ouvrage

TZ = pytz.timezone('Indian/Antananarivo')
NB_PLANNINGS_PAR_OUVRAGE = 40
TAILLE_MAX_PHOTO = 10 * 1024 * 1024


def _parse_date_locale(texte):
    """'YYYY-MM-DD HH:MM:SS' (ou 'YYYY-MM-DD') en heure de Madagascar -> datetime aware, ou None."""
    texte = str(texte or '').strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return TZ.localize(datetime.strptime(texte, fmt))
        except ValueError:
            continue
    return None


def _premier_responsable(ouvrage_id, quand):
    """Premier responsable de l'ouvrage a la date donnee (principal d'abord, puis le plus ancien)."""
    jour = quand.astimezone(TZ).date()
    from django.db.models import Q
    lien = (
        EmployeOuvrages.objects.filter(ouvrage_id=ouvrage_id, date_debut__lte=jour)
        .filter(Q(date_fin__isnull=True) | Q(date_fin__gte=jour))
        .select_related('employe')
        .order_by('-est_responsable_principal', 'date_debut', 'created_at')
        .first()
    )
    if lien is None:  # aucun responsable a cette date : le premier connu pour cet ouvrage
        lien = (
            EmployeOuvrages.objects.filter(ouvrage_id=ouvrage_id).select_related('employe')
            .order_by('-est_responsable_principal', 'date_debut', 'created_at').first()
        )
    return lien.employe if lien else None


def _nb_photos_par_activite(ids_par_table):
    """{id: nombre de photos} calcule en SQL (occurrences de 'data:image/'), sans charger le base64."""
    marque = 'data:image/'
    out = {}
    for table, ids in ids_par_table.items():
        col = champ(table, 'photo')
        nb = (Length(col) - Length(Replace(col, Value(marque), Value('')))) / Value(len(marque))
        for ident, n in (MODELES[table].objects.filter(id__in=ids)
                         .annotate(nb=nb).values_list('id', 'nb')):
            out[ident] = int(n or 0)
    return out


def _classer_activites(nom_dossier, fiches):
    """Fiches de poste classees par ressemblance avec le nom du dossier."""
    jetons = _jetons_dossier(nom_dossier)
    classees = []
    for fiche in fiches:
        score = _score_ouvrage(jetons, _jetons_dossier(fiche['tache']))
        if score >= 0.4:
            classees.append({'id': fiche['id'], 'nom': fiche['tache'], 'score': round(score, 2)})
    classees.sort(key=lambda c: -c['score'])
    return classees[:6]


@employe_required
@require_http_methods(['POST'])
def api_photos_planning_analyser(request):
    """Reçoit {"dossiers": [{"chemin": "...", "date_premiere_photo": "YYYY-MM-DD HH:MM:SS"}, ...]}.

    Pour chaque dossier : ouvrages candidats (avec leurs plannings recents) et activites candidates ;
    `activites` donne le catalogue complet pour le choix manuel.
    """
    try:
        payload = json.loads(request.body or '{}')
    except ValueError:
        return JsonResponse({'success': False, 'error': 'JSON invalide'}, status=400)

    resoudre = _construire_resolveur(request.user)
    fiches = [
        {'id': str(f.id), 'tache': f.tache, 'dans_planning': f.dans_planning}
        for f in FichePoste.objects.all().order_by('-dans_planning', 'tache')
    ]
    cache_plannings = {}
    resultats = []
    for entree in payload.get('dossiers', [])[:5000]:
        chemin = entree.get('chemin') if isinstance(entree, dict) else str(entree)
        date_photo = _parse_date_locale(entree.get('date_premiere_photo')) if isinstance(entree, dict) else None
        resultat, segments, idx_ouvrage, _meilleurs = resoudre(chemin)
        nom_activite = segments[idx_ouvrage + 1] if idx_ouvrage is not None and idx_ouvrage + 1 < len(segments) else None
        resultat['activite_dossier'] = nom_activite
        resultat['date_premiere_photo'] = date_photo.strftime('%Y-%m-%d %H:%M:%S') if date_photo else None
        resultat['activites_candidates'] = _classer_activites(nom_activite, fiches) if nom_activite else []
        activites = resultat['activites_candidates']
        ecart = activites[0]['score'] - activites[1]['score'] if len(activites) > 1 else 1
        resultat['activite_auto'] = (
            activites[0]['id'] if activites and (
                (activites[0]['score'] >= 0.85 and ecart >= 0.04) or (activites[0]['score'] >= 0.7 and ecart >= 0.1)
            ) else ''
        )
        for cand in resultat['candidats']:
            if cand['id'] not in cache_plannings:
                accessibles = filter_queryset_by_permissions(Ouvrage.objects.filter(pk=cand['id']), request.user)
                if not accessibles.exists():
                    cache_plannings[cand['id']] = []
                    continue
                lignes = list(
                    ActiviteRegistre.objects.filter(
                        ouvrage_id=cand['id'], fiche_poste__isnull=False, date_debut__isnull=False)
                    .select_related('employe').order_by('-date_debut')[:NB_PLANNINGS_PAR_OUVRAGE]
                )
                ids_par_table = {}
                for a in lignes:
                    ids_par_table.setdefault(a.activite_table, []).append(a.id)
                nb_photos = _nb_photos_par_activite(ids_par_table)
                cache_plannings[cand['id']] = [
                    {
                        'id': str(a.id),
                        'fiche_id': str(a.fiche_poste_id),
                        'jour': a.jour.strftime('%Y-%m-%d'),
                        'date': a.jour.strftime('%d/%m/%Y'),
                        'statut': a.statut or '',
                        'employe': (a.employe.surnom or a.employe.nom) if a.employe else '',
                        'nb_photos': nb_photos.get(a.id, 0),
                    }
                    for a in lignes
                ]
            cand['plannings'] = cache_plannings[cand['id']]
        resultats.append(resultat)
    return JsonResponse({'success': True, 'resultats': resultats, 'activites': fiches})


@employe_required
@require_http_methods(['POST'])
def api_photos_planning_preparer(request):
    """Cree (ou retrouve) l'activite d'un dossier : {ouvrage_id, fiche_poste_id, date}.

    Idempotent : relancer l'import ne cree pas de doublon (meme ouvrage + activite + jour).
    """
    try:
        payload = json.loads(request.body or '{}')
    except ValueError:
        return JsonResponse({'success': False, 'error': 'JSON invalide'}, status=400)

    ouvrage = filter_queryset_by_permissions(Ouvrage.objects.filter(pk=payload.get('ouvrage_id')), request.user).first()
    if not ouvrage:
        return JsonResponse({'success': False, 'error': 'Ouvrage introuvable ou accès refusé'}, status=403)
    fiche = FichePoste.objects.filter(pk=payload.get('fiche_poste_id')).select_related('type_activites').first()
    if not fiche:
        return JsonResponse({'success': False, 'error': 'Activité introuvable'}, status=400)
    quand = _parse_date_locale(payload.get('date'))
    if not quand:
        return JsonResponse({'success': False, 'error': 'Date de la première photo invalide'}, status=400)

    jour = quand.astimezone(TZ).date()
    debut, fin = bornes_jour(jour)
    table = table_pour_fiche(fiche)
    if not a_cible(table):
        return JsonResponse({'success': False, 'error': "Cette activité est une absence : pas de photos"}, status=400)
    with transaction.atomic():
        existant = ActiviteRegistre.objects.filter(
            ouvrage=ouvrage, fiche_poste=fiche, date_debut__gte=debut, date_debut__lt=fin,
        ).order_by('date_debut').values_list('id', flat=True).first()
        if existant:
            return JsonResponse({'success': True, 'planning_id': str(existant), 'cree': False})
        employe = _premier_responsable(ouvrage.id, quand)
        try:
            # journée entière (heure de Madagascar) ; l'ancienne ligne plannings gardait l'heure de la photo
            planning = creer_activite(
                table, jour_=jour, fiche=fiche, employe=employe, ouvrage_id=ouvrage.id,
                statut='termine', remarque="Créé par import de photos en lot",
                type_activite_id=fiche.type_activites_id,
            )
        except MissionError as exc:
            return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    return JsonResponse({
        'success': True, 'planning_id': str(planning.id), 'cree': True,
        'employe': (employe.surnom or employe.nom) if employe else None,
    })


@employe_required
@require_http_methods(['POST'])
def api_photos_planning_importer(request):
    """Ajoute UNE photo a une activite : champs planning_id (= id de l'activite), fichier, taille_origine."""
    try:
        planning = objet_metier(uuid.UUID(str(request.POST.get('planning_id'))))
    except (TypeError, ValueError):
        planning = None
    fichier = request.FILES.get('fichier')
    if not planning or not fichier:
        return JsonResponse({'success': False, 'error': 'Planning ou fichier manquant'}, status=400)
    if not planning.ouvrage_id or not filter_queryset_by_permissions(
        Ouvrage.objects.filter(pk=planning.ouvrage_id), request.user
    ).exists():
        return JsonResponse({'success': False, 'error': 'Accès refusé'}, status=403)

    extension = os.path.splitext(fichier.name or '')[1].lower()
    if not ((fichier.content_type or '').startswith('image/') or extension in {
            '.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}):
        return JsonResponse({'success': False, 'error': "Ce n'est pas une image"}, status=400)
    if fichier.size > TAILLE_MAX_PHOTO:
        return JsonResponse({'success': False, 'error': 'Image trop lourde (10 Mo max)'}, status=413)

    taille_origine = int(request.POST.get('taille_origine') or fichier.size)
    contenu = fichier.read()
    type_mime = fichier.content_type if (fichier.content_type or '').startswith('image/') else 'image/jpeg'
    modele = type(planning)
    col_photo = champ(modele._meta.db_table, 'photo')
    with transaction.atomic():
        actuel = modele.objects.select_for_update().filter(pk=planning.pk).values_list(col_photo, flat=True).get()
        photos = _parse_planning_photo_payload(actuel)
        if any(p.get('name') == fichier.name and int(p.get('originalSize') or 0) == taille_origine for p in photos):
            return JsonResponse({'success': True, 'ignore': True})
        photos.append({
            'id': uuid.uuid4().hex,
            'name': (fichier.name or 'photo.jpg')[:180],
            'data': f'data:{type_mime};base64,{base64.b64encode(contenu).decode("ascii")}',
            'size': len(contenu),
            'originalSize': taille_origine,
            'type': type_mime,
            'date': datetime.now(TZ).isoformat(),
        })
        setattr(planning, col_photo, json.dumps(photos, ensure_ascii=True))
        planning.save(update_fields=[col_photo, 'updated_at'])
    return JsonResponse({'success': True, 'ignore': False, 'total_photos': len(photos)})
