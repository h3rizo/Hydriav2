"""Changement de compteur depuis l'application Terrain (jeton mobile), ouvert a tous les agents.

Deux endpoints, memes regles que les pages web reservees aux Directeurs (la regle metier est dans
``services_changement_compteur.remplacer_compteur_abonne`` et ``views_compteurs_releves.remplacer_compteur_tete``) :

* idempotents : un renvoi du meme changement (meme point + nouveau numero, meme compteur de tete + nouveau numero) repond
  ``duplicate: true`` sans rien recreer, quel que soit le ``local_uuid`` ;
* controle de conflit de version : le telephone envoie le numero du compteur qu'il croyait actif (``ancien_numero``) ; si le
  serveur en a un autre (changement fait entre-temps), reponse 409 ``conflict`` avec la version du serveur.
"""
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import JsonResponse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from apps.core.views_mobile_auth import mobile_auth_required

from .models import ChangementCompteurAbonne, ChangementCompteurTete, CompteurAbonne, PointEau
from .services_changement_compteur import ChangementCompteurError, remplacer_compteur_abonne
from .views_releves import RELEVES_MODALITES_AUTORISEES, _get_allowed_ouvrage_ids


def _erreur(message, status=400, **extra):
    return JsonResponse({'success': False, 'error': message, **extra}, status=status)


def _decimal(value):
    """Decimal tolerant (virgule, espaces) ; ``None`` si vide ; ``ValueError`` si illisible."""
    raw = str(value if value is not None else '').strip().replace(' ', '').replace(',', '.')
    if not raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(raw) from exc


def _texte_erreurs(exc):
    if hasattr(exc, 'message_dict'):
        return ' '.join(str(m) for messages in exc.message_dict.values() for m in messages)
    return ' '.join(str(m) for m in exc.messages)


@mobile_auth_required
@require_POST
def api_changement_compteur_abonne_mobile(request):
    data = request.POST
    local_uuid = str(data.get('local_uuid') or '').strip()
    point_id = str(data.get('point_eau_id') or '').strip()
    date_changement = parse_date(str(data.get('date_changement') or '').strip())
    nouveau_numero = str(data.get('nouveau_numero') or '').strip()
    ancien_numero = str(data.get('ancien_numero') or '').strip()
    motif = str(data.get('motif') or '').strip()
    explication = str(data.get('explication') or '').strip()
    illisible = str(data.get('ancien_compteur_illisible', '')).lower() in ('1', 'true', 'yes', 'on')
    if not point_id or not date_changement or not nouveau_numero or not local_uuid:
        return _erreur('Point d eau, date, nouveau numero et identifiant local sont obligatoires.')
    if motif not in dict(ChangementCompteurAbonne.MOTIF_CHOICES) or len(explication) < 5:
        return _erreur('Un motif valide et une explication (5 caracteres au moins) sont obligatoires.')
    try:
        index_initial_nouveau = _decimal(data.get('index_initial_nouveau'))
        index_retrait = _decimal(data.get('index_retrait'))
        estimation = _decimal(data.get('consommation_ancienne_estimee'))
    except ValueError:
        return _erreur('Les index saisis sont invalides.')
    if index_initial_nouveau is None or index_initial_nouveau < 0:
        return _erreur("L'index initial du nouveau compteur est obligatoire (positif ou nul).")

    allowed_ouvrage_ids = _get_allowed_ouvrage_ids(request.user, modalites_paiement=RELEVES_MODALITES_AUTORISEES)
    point = PointEau.objects.filter(id=point_id, ouvrage_id__in=allowed_ouvrage_ids).select_related(
        'compteur_abonne_actuel').first()
    if not point:
        return _erreur('Point d eau introuvable ou non autorise.', 404)

    # Idempotence : ce nouveau compteur est deja installe par un changement sur ce point.
    deja = ChangementCompteurAbonne.objects.filter(
        point_eau=point, nouveau_compteur__numero__iexact=nouveau_numero).first()
    if deja:
        return JsonResponse({'success': True, 'duplicate': True, 'id': str(deja.id), 'local_uuid': local_uuid,
                             'compteur': _compteur_json(deja.nouveau_compteur)})

    # Conflit de version : le compteur actif du serveur n'est plus celui que le telephone croyait actif (compare par numero :
    # un changement fait hors ligne peut en suivre un autre dont le telephone ne connait pas encore l'identifiant).
    actuel = point.compteur_abonne_actuel
    if actuel and actuel.numero.casefold() != ancien_numero.casefold():
        return _erreur(
            "Conflit : le compteur de ce point d'eau a ete modifie depuis la synchronisation.", 409,
            conflict=True, server_value={'compteur': _compteur_json(actuel)},
        )

    try:
        changement, _, nouveau = remplacer_compteur_abonne(
            user=request.user, allowed_ouvrage_ids=allowed_ouvrage_ids, point_eau_id=point.id,
            date_changement=date_changement, nouveau_numero=nouveau_numero, ancien_numero=ancien_numero,
            index_initial_nouveau=index_initial_nouveau, index_retrait=index_retrait, estimation=estimation,
            motif=motif, explication=explication, illisible=illisible,
        )
    except ChangementCompteurError as exc:
        return _erreur(exc.message, exc.status)
    except ValidationError as exc:
        return _erreur(_texte_erreurs(exc))
    except IntegrityError:
        return _erreur('Le changement entre en conflit avec des donnees existantes.')
    return JsonResponse({
        'success': True, 'id': str(changement.id), 'local_uuid': local_uuid, 'compteur': _compteur_json(nouveau),
        'volume_avant_changement': float(changement.volume_ancien),
    })


def _compteur_json(compteur):
    if not compteur:
        return None
    return {'id': str(compteur.id), 'numero': compteur.numero}


def _tete_json(compteur):
    return {'id': str(compteur.id), 'numero': compteur.numerocompteur}


@mobile_auth_required
@require_POST
def api_changement_compteur_tete_mobile(request):
    from apps.organization.views_compteurs_releves import _allowed_compteurs_queryset, remplacer_compteur_tete

    data = request.POST
    local_uuid = str(data.get('local_uuid') or '').strip()
    compteur_id = str(data.get('compteur_id') or '').strip()
    date_changement = parse_date(str(data.get('date_changement') or '').strip())
    nouveau_numero = str(data.get('nouveau_numero') or '').strip()
    motif = str(data.get('motif') or '').strip()
    explication = str(data.get('explication') or '').strip()
    ancien_numero = str(data.get('ancien_numero') or '').strip()
    marque = str(data.get('nouvelle_marque') or '').strip() or None
    modele = str(data.get('nouveau_modele') or '').strip() or None
    if not compteur_id or not date_changement or not nouveau_numero or not local_uuid:
        return _erreur('Compteur, date, nouveau numero et identifiant local sont obligatoires.')
    try:
        index_retrait = _decimal(data.get('index_retrait'))
        index_initial_nouveau = _decimal(data.get('index_initial_nouveau'))
    except ValueError:
        return _erreur('Les index saisis sont invalides.')
    if index_retrait is None or index_initial_nouveau is None:
        return _erreur("L'index de retrait et l'index initial du nouveau compteur sont obligatoires.")

    try:
        compteur = _allowed_compteurs_queryset(request.user).filter(id=compteur_id).first()
    except (ValueError, ValidationError):
        compteur = None
    if not compteur:
        return _erreur('Compteur de tete introuvable ou non autorise.', 404)

    # On suit la chaine des remplacements deja faits : le nouveau numero y est deja (rejeu), ou le compteur actif est celui
    # que le telephone croyait actif (changements successifs faits hors ligne), ou c'est un conflit.
    actif = compteur
    while True:
        sortant = ChangementCompteurTete.objects.select_related('nouveau_compteur').filter(ancien_compteur=actif).first()
        if not sortant:
            break
        if sortant.nouveau_compteur.numerocompteur.strip().casefold() == nouveau_numero.casefold():
            return JsonResponse({'success': True, 'duplicate': True, 'id': str(sortant.id), 'local_uuid': local_uuid,
                                 'compteur': _tete_json(sortant.nouveau_compteur)})
        actif = sortant.nouveau_compteur
    if actif.id != compteur.id and actif.numerocompteur.strip().casefold() != ancien_numero.casefold():
        return _erreur(
            'Conflit : ce compteur de tete a deja ete remplace depuis la synchronisation.', 409,
            conflict=True, server_value={'compteur': _tete_json(actif)},
        )
    compteur = actif

    try:
        changement, _, nouveau = remplacer_compteur_tete(
            request.user, compteur, date_changement, index_retrait, index_initial_nouveau,
            nouveau_numero, marque, modele, motif, explication,
        )
    except ValidationError as exc:
        return _erreur(_texte_erreurs(exc))
    except IntegrityError:
        return _erreur('Le changement entre en conflit avec des donnees existantes.')
    return JsonResponse({'success': True, 'id': str(changement.id), 'local_uuid': local_uuid,
                         'compteur': _tete_json(nouveau)})
