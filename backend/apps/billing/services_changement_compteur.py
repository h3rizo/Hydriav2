"""Changement de compteur d'un abonne : regle metier unique, partagee par la vue web (Directeurs) et l'endpoint mobile (tous les agents).

La vue web et l'API Terrain valident chacune leur acces ; le remplacement lui-meme (cloture de l'ancien compteur, creation du
nouveau, rupture documentee) vit ici pour ne jamais diverger.
"""
from decimal import Decimal

from django.db import transaction

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import ChangementCompteurAbonne, CompteurAbonne, ConsoCarteSociale, PointEau, Releve
from .services_compteurs_abonnes import build_consumption_segments, save_consumption_segments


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


def raison_blocage_correction(changement):
    """Message expliquant pourquoi un changement ne peut plus etre corrige, ou None s'il est corrigeable."""
    if ChangementCompteurAbonne.objects.filter(ancien_compteur_id=changement.nouveau_compteur_id).exists():
        return "Le nouveau compteur a deja ete remplace a son tour : ce changement ne peut plus etre corrige."
    releve = changement.releve_facture
    if releve is None:
        return None
    if (releve.numeroDiameX or '').strip() or releve.statut == 'paye' or releve.montantpaye:
        return "La facture qui inclut ce changement est payee ou enregistree dans DiameX."
    if releve.facture_imprimee:
        return "La facture qui inclut ce changement est deja imprimee (irreversible)."
    return None


def _fmt(valeur):
    return format(Decimal(str(valeur)).normalize(), 'f') if valeur is not None else '-'


def corriger_changement_compteur_abonne(*, user, allowed_ouvrage_ids, changement_id, date_changement,
                                        ancien_numero, nouveau_numero, index_retrait, index_initial_nouveau,
                                        estimation, motif, explication, illisible, motif_correction):
    """Corrige une saisie erronee : changement, ancien et nouveau compteur, et la facture non imprimee qui
    l'inclut (segments, ancien index, volumes ; le montant repasse par la facturation).

    Renvoie ``(changement, releve_recalcule_ou_None)``. Leve ``ChangementCompteurError`` ou ``ValidationError``."""
    if not motif_correction:
        raise ChangementCompteurError('Indiquez la raison de la correction.')
    with transaction.atomic():
        changement = ChangementCompteurAbonne.objects.select_for_update(of=('self',)).select_related(
            'point_eau', 'releve_precedent', 'releve_facture'
        ).filter(id=changement_id, point_eau__ouvrage_id__in=allowed_ouvrage_ids).first()
        if not changement:
            raise ChangementCompteurError("Changement de compteur introuvable ou non autorise.", 404)
        blocage = raison_blocage_correction(changement)
        if blocage:
            raise ChangementCompteurError(blocage, 409)

        point_eau = changement.point_eau
        releve = changement.releve_facture
        ancien = CompteurAbonne.objects.select_for_update().get(id=changement.ancien_compteur_id)
        nouveau = CompteurAbonne.objects.select_for_update().get(id=changement.nouveau_compteur_id)

        precedent = changement.releve_precedent
        if precedent and date_changement < precedent.datereleve:
            raise ChangementCompteurError(
                f"La date du changement precede le releve du {precedent.datereleve:%d/%m/%Y}.")
        if releve and date_changement > releve.datereleve:
            raise ChangementCompteurError(
                f"La date du changement depasse le releve du {releve.datereleve:%d/%m/%Y} qui l'a facture.")

        ancien_numero = ancien_numero or ancien.numero
        if not nouveau_numero:
            raise ChangementCompteurError('Le numero du nouveau compteur est obligatoire.')
        if nouveau_numero.casefold() == ancien_numero.casefold():
            raise ChangementCompteurError('Le nouveau compteur doit avoir un autre numero.')
        for numero, compteur in ((ancien_numero, ancien), (nouveau_numero, nouveau)):
            if CompteurAbonne.objects.filter(numero__iexact=numero).exclude(id__in=[ancien.id, nouveau.id]).exists():
                raise ChangementCompteurError(f'Le numero de compteur {numero} existe deja.')

        index_reference = Decimal(str(changement.index_reference_ancien))
        if illisible:
            if estimation is None or estimation < 0:
                raise ChangementCompteurError(
                    "Une consommation estimee positive ou nulle est obligatoire si l'ancien compteur est illisible.")
            index_retrait = index_reference
        elif index_retrait is None:
            raise ChangementCompteurError("L'index de retrait est obligatoire.")

        avant = {
            'Date': changement.date_changement.strftime('%d/%m/%Y'),
            'Ancien compteur': ancien.numero, 'Index de retrait': _fmt(changement.index_retrait),
            'Nouveau compteur': nouveau.numero, 'Index initial': _fmt(changement.index_initial_nouveau),
            'Illisible': 'oui' if changement.ancien_compteur_illisible else 'non',
            'Estimation': _fmt(changement.consommation_ancienne_estimee), 'Motif': changement.motif,
        }

        # Deux numeros echanges : liberer l'unicite avant d'enregistrer les nouveaux
        if ancien.numero.casefold() == nouveau_numero.casefold() or nouveau.numero.casefold() == ancien_numero.casefold():
            CompteurAbonne.objects.filter(id=nouveau.id).update(numero=f'TMP-{nouveau.id}')
        ancien.numero = ancien_numero
        ancien.date_retrait = date_changement
        ancien.index_retrait = index_retrait
        ancien.statut = 'perdu' if motif == 'vole' else 'hors_service'
        ancien.full_clean()
        ancien.save()
        nouveau.numero = nouveau_numero
        nouveau.date_installation = date_changement
        nouveau.index_initial = index_initial_nouveau
        nouveau.full_clean()
        nouveau.save()

        changement.date_changement = date_changement
        changement.index_retrait = index_retrait
        changement.index_initial_nouveau = index_initial_nouveau
        changement.motif = motif
        changement.ancien_compteur_illisible = illisible
        changement.consommation_ancienne_estimee = estimation if illisible else None
        apres = {
            'Date': date_changement.strftime('%d/%m/%Y'),
            'Ancien compteur': ancien_numero, 'Index de retrait': _fmt(index_retrait),
            'Nouveau compteur': nouveau_numero, 'Index initial': _fmt(index_initial_nouveau),
            'Illisible': 'oui' if illisible else 'non',
            'Estimation': _fmt(changement.consommation_ancienne_estimee), 'Motif': motif,
        }
        modifs = '; '.join(f'{cle} {avant[cle]} -> {apres[cle]}' for cle in avant if avant[cle] != apres[cle])
        auteur = getattr(user, 'username', '') or '?'
        trace = (f"[CORRECTION {timezone.localtime():%d/%m/%Y %H:%M} par {auteur}] "
                 f"{modifs or 'aucune valeur modifiee'}. Raison : {motif_correction}")
        changement.explication = f"{(explication or changement.explication).strip()}\n{trace}"
        changement.full_clean()
        changement.save()

        if releve is not None:
            changements = list(ChangementCompteurAbonne.objects.select_related(
                'ancien_compteur', 'nouveau_compteur', 'releve_precedent'
            ).filter(releve_facture=releve).order_by('date_changement', 'created_at'))
            point_eau.refresh_from_db(fields=['compteur_abonne_actuel'])
            calcul = build_consumption_segments(
                point_eau, precedent, releve.datereleve, releve.nouvelindex, changements=changements)
            save_consumption_segments(releve, calcul)
            volume_carte_sociale = Decimal(str(sum(
                (c.volume_total or 0) for c in ConsoCarteSociale.objects.filter(releve=releve)
            )))
            volume_non_facture = Decimal(str(releve.volume_non_facture or 0))
            consommation = calcul['volume_total']
            volume_facture = consommation - volume_carte_sociale - volume_non_facture
            if volume_facture < 0:
                raise ValidationError(
                    f"Apres correction, le volume facture du releve du {releve.datereleve:%d/%m/%Y} serait negatif.")
            releve.ancienindex = float(calcul['ancien_index'])
            releve.consommation = float(consommation)
            releve.volume_carte_sociale = float(volume_carte_sociale)
            releve.volume_facture = float(volume_facture)
            releve.montant = None  # recalcule par la facturation
            releve.save(update_fields=['ancienindex', 'consommation', 'volume_carte_sociale',
                                       'volume_facture', 'montant'])
    return changement, releve
