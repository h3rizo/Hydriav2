"""Pieces jointes RH des employes et alertes d'echeance des CDD.

Toutes les reponses API sont en JSON (y compris en erreur). Les fichiers sont servis
par une vue controlee (droits + perimetre d'organisation), jamais par un lien direct.
"""
import logging
import mimetypes
import os
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .models import Contrat, Employe
from .models_documents import (
    DocumentEmploye,
    EXTENSIONS_AUTORISEES,
    TAILLE_MAX_OCTETS,
)
from .permissions import has_admin_compta_access

logger = logging.getLogger(__name__)

TZ_MADAGASCAR_NAME = 'Indian/Antananarivo'
JOURS_ALERTE_CDD = 30


def aujourdhui_madagascar():
    import pytz
    return timezone.now().astimezone(pytz.timezone(TZ_MADAGASCAR_NAME)).date()


def peut_gerer_documents_rh(user):
    """Acces complet a tous les documents RH (administration / direction)."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return bool(getattr(user, 'is_superuser', False) or has_admin_compta_access(user))


def _est_caissier(user):
    from .permissions import get_user_poste_name, _normalize_poste_name
    return 'caissier' in _normalize_poste_name(get_user_poste_name(user) or '')


def types_documents_autorises(user):
    """None = tous les types ; sinon ensemble des types accessibles (vide = aucun).

    La caissiere, qui saisit les dotations, ne voit que les mises a disposition
    d'equipements (jamais les contrats ni les avertissements).
    """
    if peut_gerer_documents_rh(user):
        return None
    if user and getattr(user, 'is_authenticated', False) and _est_caissier(user):
        return {DocumentEmploye.TYPE_MISE_A_DISPOSITION}
    return set()


def peut_gerer_mises_a_disposition(user):
    autorises = types_documents_autorises(user)
    return autorises is None or DocumentEmploye.TYPE_MISE_A_DISPOSITION in autorises


def employes_du_perimetre(user):
    """Employes visibles par l'utilisateur (meme regle que la liste des employes)."""
    qs = Employe.objects.all()
    if getattr(user, 'is_superuser', False):
        return qs
    from apps.organization.scoping import get_employee_list_organisations
    organisations = get_employee_list_organisations(user)
    if organisations is None:
        employe = getattr(user, 'employe', None)
        organisation = getattr(getattr(employe, 'base', None), 'organisation', None)
        if not organisation:
            return qs.none()
        return qs.filter(base__organisation=organisation)
    return qs.filter(base__organisation__in=list(organisations))


def _erreur(message, status=400):
    return JsonResponse({'success': False, 'message': message}, status=status)


def _serialiser(doc):
    return {
        'id': str(doc.id),
        'type_document': doc.type_document,
        'type_label': doc.get_type_document_display(),
        'titre': doc.titre,
        'date_document': doc.date_document.isoformat() if doc.date_document else '',
        'notes': doc.notes,
        'nom_fichier': doc.nom_fichier_origine or os.path.basename(doc.fichier.name),
        'taille_octets': doc.taille_octets,
        'contrat_id': str(doc.contrat_id) if doc.contrat_id else '',
        'contrat_label': (
            f"Contrat du {doc.contrat.debut_contrat.strftime('%d/%m/%Y')}" if doc.contrat_id else ''
        ),
        'fiche_stock_id': str(doc.fiche_stock_id) if doc.fiche_stock_id else '',
        'ajoute_par': getattr(doc.ajoute_par, 'username', '') if doc.ajoute_par_id else '',
        'created_at': timezone.localtime(doc.created_at).strftime('%d/%m/%Y %H:%M'),
        'url': f"/api/documents-employe/document/{doc.id}/fichier/",
    }


@login_required
@require_GET
def api_documents_employe(request, employe_id):
    autorises = types_documents_autorises(request.user)
    if autorises is not None and not autorises:
        return _erreur("Acces reserve a l'administration RH.", 403)
    employe = employes_du_perimetre(request.user).filter(pk=employe_id).first()
    if not employe:
        return _erreur("Employe introuvable ou hors perimetre.", 404)

    docs = DocumentEmploye.objects.filter(employe=employe).select_related('contrat', 'ajoute_par')
    contrat_id = (request.GET.get('contrat') or '').strip()
    fiche_id = (request.GET.get('fiche') or '').strip()
    types = [t for t in (request.GET.get('types') or '').split(',') if t]
    try:
        if contrat_id:
            docs = docs.filter(contrat_id=contrat_id)
        if fiche_id:
            docs = docs.filter(fiche_stock_id=fiche_id)
    except Exception:
        return _erreur("Identifiant invalide.")
    if types:
        docs = docs.filter(type_document__in=types)
    if autorises is not None:
        docs = docs.filter(type_document__in=autorises)

    contrats = Contrat.objects.filter(employe=employe).order_by('-debut_contrat')
    if autorises is not None:
        contrats = contrats.none()
    return JsonResponse({
        'success': True,
        'employe': {'id': str(employe.id), 'nom': employe.nom_affichage},
        'documents': [_serialiser(d) for d in docs],
        'types': [
            {'value': v, 'label': l} for v, l in DocumentEmploye.TYPE_CHOICES
            if autorises is None or v in autorises
        ],
        'contrats': [
            {
                'id': str(c.id),
                'label': f"Contrat du {c.debut_contrat.strftime('%d/%m/%Y')}"
                         + (f" ({c.nature_contrat})" if c.nature_contrat else ''),
            }
            for c in contrats
        ],
        'extensions': sorted(EXTENSIONS_AUTORISEES),
        'taille_max_mo': TAILLE_MAX_OCTETS // (1024 * 1024),
    })


@login_required
@require_POST
def api_document_employe_upload(request, employe_id):
    autorises = types_documents_autorises(request.user)
    if autorises is not None and not autorises:
        return _erreur("Acces reserve a l'administration RH.", 403)
    employe = employes_du_perimetre(request.user).filter(pk=employe_id).first()
    if not employe:
        return _erreur("Employe introuvable ou hors perimetre.", 404)

    fichier = request.FILES.get('fichier')
    if not fichier:
        return _erreur("Aucun fichier recu.")
    ext = os.path.splitext(fichier.name or '')[1].lower()
    if ext not in EXTENSIONS_AUTORISEES:
        return _erreur(f"Format {ext or 'inconnu'} refuse (autorises : {', '.join(sorted(EXTENSIONS_AUTORISEES))}).")
    if fichier.size > TAILLE_MAX_OCTETS:
        return _erreur(f"Fichier trop volumineux (max {TAILLE_MAX_OCTETS // (1024 * 1024)} Mo).")

    type_document = (request.POST.get('type_document') or '').strip()
    if type_document not in dict(DocumentEmploye.TYPE_CHOICES):
        return _erreur("Type de document invalide.")
    if autorises is not None and type_document not in autorises:
        return _erreur("Vous n'etes pas autorise a ajouter ce type de document.", 403)

    contrat = None
    contrat_id = (request.POST.get('contrat_id') or '').strip()
    if contrat_id:
        try:
            contrat = Contrat.objects.filter(pk=contrat_id, employe=employe).first()
        except Exception:
            contrat = None
        if not contrat:
            return _erreur("Contrat introuvable pour cet employe.")
    if type_document in DocumentEmploye.TYPES_CONTRAT and not contrat:
        return _erreur("Un contrat signe ou un avenant doit etre rattache a un contrat.")

    fiche_stock_id = (request.POST.get('fiche_stock_id') or '').strip() or None
    if fiche_stock_id:
        from apps.inventory.models import FicheStock
        try:
            ok = FicheStock.objects.filter(pk=fiche_stock_id, employee=employe).exists()
        except Exception:
            ok = False
        if not ok:
            return _erreur("Dotation introuvable pour cet employe.")

    date_document = None
    date_raw = (request.POST.get('date_document') or '').strip()
    if date_raw:
        try:
            annee, mois, jour = (int(x) for x in date_raw.split('-'))
            from datetime import date
            date_document = date(annee, mois, jour)
        except (ValueError, TypeError):
            return _erreur("Date du document invalide (AAAA-MM-JJ).")

    doc = DocumentEmploye(
        employe=employe,
        contrat=contrat,
        fiche_stock_id=fiche_stock_id,
        type_document=type_document,
        titre=(request.POST.get('titre') or '').strip()[:255],
        date_document=date_document,
        notes=(request.POST.get('notes') or '').strip(),
        nom_fichier_origine=(fichier.name or '')[:255],
        taille_octets=fichier.size or 0,
        ajoute_par=request.user,
    )
    doc.fichier.save(fichier.name, fichier, save=False)
    doc.save()
    logger.info("[INFO] Document RH %s ajoute pour l'employe %s par %s", doc.id, employe.id, request.user.username)
    return JsonResponse({'success': True, 'message': 'Document ajoute.', 'document': _serialiser(doc)})


def _document_du_perimetre(user, document_id):
    docs = DocumentEmploye.objects.select_related('contrat', 'ajoute_par').filter(
        pk=document_id, employe__in=employes_du_perimetre(user),
    )
    autorises = types_documents_autorises(user)
    if autorises is not None:
        docs = docs.filter(type_document__in=autorises)
    return docs.first()


@login_required
@require_POST
def api_document_employe_delete(request, document_id):
    if types_documents_autorises(request.user) == set():
        return _erreur("Acces reserve a l'administration RH.", 403)
    doc = _document_du_perimetre(request.user, document_id)
    if not doc:
        return _erreur("Document introuvable ou hors perimetre.", 404)
    stockage, nom = doc.fichier.storage, doc.fichier.name
    doc.delete()
    try:
        if nom and stockage.exists(nom):
            stockage.delete(nom)
    except Exception as exc:  # le document est supprime meme si le fichier resiste
        logger.warning("[WARNING] Fichier RH %s non supprime : %s", nom, exc)
    return JsonResponse({'success': True, 'message': 'Document supprime.'})


@login_required
@require_GET
def api_document_employe_fichier(request, document_id):
    if types_documents_autorises(request.user) == set():
        return _erreur("Acces reserve a l'administration RH.", 403)
    doc = _document_du_perimetre(request.user, document_id)
    if not doc:
        return _erreur("Document introuvable ou hors perimetre.", 404)
    try:
        handle = doc.fichier.open('rb')
    except (FileNotFoundError, OSError):
        return _erreur("Fichier absent du serveur.", 404)
    nom = doc.nom_fichier_origine or os.path.basename(doc.fichier.name)
    content_type = mimetypes.guess_type(nom)[0] or 'application/octet-stream'
    inline = content_type == 'application/pdf' or content_type.startswith('image/')
    return FileResponse(handle, as_attachment=not inline, filename=nom, content_type=content_type)


def alertes_cdd(user, jours=JOURS_ALERTE_CDD):
    """CDD en cours dont l'echeance est depassee ou tombe dans les `jours` prochains.

    Un CDD est "en cours" si l'employe est actif, que le contrat n'est pas clos
    (fin_contrat vide ou future) et qu'aucun contrat plus recent ne l'a remplace.
    """
    today = aujourdhui_madagascar()
    limite = today + timedelta(days=jours)
    employes = employes_du_perimetre(user).filter(
        Q(date_debauchage__isnull=True) | Q(date_debauchage__gte=today)
    )
    candidats = list(
        Contrat.objects.filter(
            employe__in=employes,
            nature_contrat='CDD',
            date_fin_cdd__isnull=False,
            date_fin_cdd__lte=limite,
        ).select_related('employe', 'poste')
    )
    if not candidats:
        return []
    from django.db.models import Max
    derniers_debuts = dict(
        Contrat.objects.filter(employe_id__in={c.employe_id for c in candidats})
        .values('employe_id').annotate(m=Max('debut_contrat')).values_list('employe_id', 'm')
    )
    alertes = []
    for c in candidats:
        if c.fin_contrat and c.fin_contrat < today:
            continue
        if derniers_debuts.get(c.employe_id) and c.debut_contrat < derniers_debuts[c.employe_id]:
            continue
        jours_restants = (c.date_fin_cdd - today).days
        alertes.append({
            'contrat_id': str(c.id),
            'employe_id': str(c.employe_id),
            'employe_nom': c.employe.nom_affichage,
            'poste': c.poste.nom_poste if c.poste else '',
            'date_fin_cdd': c.date_fin_cdd,
            'jours_restants': jours_restants,
            'jours_depasses': max(0, -jours_restants),
            'depasse': jours_restants < 0,
        })
    alertes.sort(key=lambda a: a['jours_restants'])
    return alertes


def alertes_debauche(user):
    """Employes actifs dont la date de debauchage est renseignee mais pas encore passee.

    L'employe reste actif jusqu'a cette date incluse ; la date sert d'alerte au
    responsable administratif pour regulariser le contrat (renouvellement, avenant
    ou depart effectif). Triees par date la plus proche.
    """
    today = aujourdhui_madagascar()
    employes = (
        employes_du_perimetre(user)
        .filter(date_debauchage__isnull=False, date_debauchage__gte=today)
        .select_related('poste')
        .order_by('date_debauchage', 'nom')
    )
    return [{
        'employe_id': str(e.id),
        'employe_nom': e.nom_affichage,
        'poste': e.poste.nom_poste if e.poste else '',
        'date_debauchage': e.date_debauchage,
        'jours_restants': (e.date_debauchage - today).days,
    } for e in employes]


@login_required
@require_GET
def api_alertes_cdd(request):
    if not peut_gerer_documents_rh(request.user):
        return _erreur("Acces reserve a l'administration RH.", 403)
    alertes = alertes_cdd(request.user)
    for a in alertes:
        a['date_fin_cdd'] = a['date_fin_cdd'].isoformat()
    return JsonResponse({'success': True, 'jours': JOURS_ALERTE_CDD, 'alertes': alertes})
