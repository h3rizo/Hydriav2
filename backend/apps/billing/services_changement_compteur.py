"""Changement de compteur d'un abonne : regle metier unique, partagee par la vue web (Directeurs) et l'endpoint mobile (tous les agents).

La vue web et l'API Terrain valident chacune leur acces ; le remplacement lui-meme (cloture de l'ancien compteur, creation du
nouveau, rupture documentee) vit ici pour ne jamais diverger.
"""
from decimal import Decimal

from django.db import transaction

from .models import ChangementCompteurAbonne, CompteurAbonne, PointEau, Releve


class ChangementCompteurError(Exception):
    """Refus metier (message affichable) avec le code HTTP a renvoyer."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def remplacer_compteur_abonne(*, user, allowed_ouvrage_ids, point_eau_id, date_changement, nouveau_numero,
                              ancien_numero, index_initial_nouveau, index_retrait, estimation, motif,
                              explication, illisible):
    """Remplace le compteur actif du point d'eau ; renvoie ``(changement, ancien_compteur, nouveau_compteur)``.

    Leve ``ChangementCompteurError`` (refus metier) ou ``ValidationError`` (validation des modeles)."""
    with transaction.atomic():
        point_eau = PointEau.objects.select_for_update().filter(
            id=point_eau_id, ouvrage_id__in=allowed_ouvrage_ids
        ).first()
        if not point_eau:
            raise ChangementCompteurError("Point d eau introuvable ou non autorise.", 404)

        dernier_releve = Releve.objects.select_for_update().filter(
            point_eau=point_eau
        ).order_by('-datereleve', '-created_at').first()
        if dernier_releve and date_changement < dernier_releve.datereleve:
            raise ChangementCompteurError(
                'Le changement est anterieur au dernier releve. Les factures historiques ne seront pas reecrites.'
            )

        ancien_compteur = point_eau.compteur_abonne_actuel
        if ancien_compteur:
            ancien_compteur = CompteurAbonne.objects.select_for_update().get(id=ancien_compteur.id)
            if ancien_numero and ancien_numero.casefold() != ancien_compteur.numero.casefold():
                raise ChangementCompteurError("Le numero de l'ancien compteur ne correspond pas au compteur actif.")
        else:
            if not ancien_numero:
                raise ChangementCompteurError("Le numero de l'ancien compteur est obligatoire pour initialiser l'historique.")
            if CompteurAbonne.objects.filter(numero__iexact=ancien_numero).exists():
                raise ChangementCompteurError("Ce numero d'ancien compteur existe deja.")
            installation = date_changement
            if point_eau.datebranchement:
                installation = point_eau.datebranchement.date() if hasattr(point_eau.datebranchement, 'date') else point_eau.datebranchement
            elif dernier_releve:
                installation = dernier_releve.datereleve
            ancien_compteur = CompteurAbonne.objects.create(
                point_eau=point_eau,
                numero=ancien_numero,
                date_installation=installation,
                index_initial=Decimal(str(dernier_releve.ancienindex if dernier_releve else 0)),
            )

        if nouveau_numero.casefold() == ancien_compteur.numero.casefold():
            raise ChangementCompteurError('Le nouveau compteur doit avoir un autre numero.')
        if CompteurAbonne.objects.filter(numero__iexact=nouveau_numero).exists():
            raise ChangementCompteurError('Ce numero de compteur existe deja.')

        changement_entrant_en_attente = ChangementCompteurAbonne.objects.filter(
            nouveau_compteur=ancien_compteur, releve_facture__isnull=True
        ).first()
        if changement_entrant_en_attente:
            index_reference = Decimal(str(changement_entrant_en_attente.index_initial_nouveau))
        else:
            index_reference = Decimal(str(
                dernier_releve.nouvelindex if dernier_releve else ancien_compteur.index_initial
            ))
        if illisible:
            if estimation is None or estimation < 0:
                raise ChangementCompteurError("Une consommation estimee positive ou nulle est obligatoire si l'ancien compteur est illisible.")
            index_retrait = index_reference
        elif index_retrait is None:
            raise ChangementCompteurError("L'index de retrait est obligatoire.")

        nouveau_compteur = CompteurAbonne(
            point_eau=point_eau,
            numero=nouveau_numero,
            date_installation=date_changement,
            index_initial=index_initial_nouveau,
        )
        nouveau_compteur.full_clean()
        nouveau_compteur.save()

        ancien_compteur.date_retrait = date_changement
        ancien_compteur.index_retrait = index_retrait
        ancien_compteur.statut = 'perdu' if motif == 'vole' else 'hors_service'
        ancien_compteur.full_clean()
        ancien_compteur.save(update_fields=['date_retrait', 'index_retrait', 'statut', 'updated_at'])

        changement = ChangementCompteurAbonne(
            point_eau=point_eau,
            ancien_compteur=ancien_compteur,
            nouveau_compteur=nouveau_compteur,
            releve_precedent=dernier_releve,
            date_changement=date_changement,
            index_reference_ancien=index_reference,
            index_retrait=index_retrait,
            index_initial_nouveau=index_initial_nouveau,
            motif=motif,
            explication=explication,
            ancien_compteur_illisible=illisible,
            consommation_ancienne_estimee=estimation if illisible else None,
            created_by=user,
        )
        changement.full_clean()
        changement.save()
        point_eau.compteur_abonne_actuel = nouveau_compteur
        point_eau.save(update_fields=['compteur_abonne_actuel'])
    return changement, ancien_compteur, nouveau_compteur
