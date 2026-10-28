"""Acces base de donnees pour les seuils des compteurs de tete.

La logique de calcul est dans `seuils_compteurs` (module pur) ; ce fichier ne fait
que lire les releves, enregistrer les propositions et tracer les validations.
"""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from . import seuils_compteurs as sc
from .models import (
    CompteurTete,
    HistoriqueSeuilCompteurTete,
    ReleveCompteurTete,
    SeuilCompteurTete,
)


def _dec(valeur):
    return None if valeur is None else Decimal(str(round(valeur, 2)))


def obtenir_seuil(compteur):
    """Fiche seuil du compteur, creee en mode « propose » si absente."""
    seuil, _ = SeuilCompteurTete.objects.get_or_create(compteur_tete=compteur)
    return seuil


def periodes_du_compteur(compteur):
    """Periodes entre deux releves (le releve initial n'est pas une periode)."""
    releves = list(
        ReleveCompteurTete.objects.filter(compteur_tete=compteur)
        .order_by('date_releve', 'created_at', 'id')
    )
    periodes = []
    for precedent, releve in zip(releves, releves[1:]):
        periodes.append(sc.Periode(
            date_fin=releve.date_releve,
            jours=max((releve.date_releve - precedent.date_releve).days, 1),
            volume_tete=float(releve.volume_tete or 0),
            volume_aval=float(releve.volume_aval or 0),
            a_verifier=releve.a_verifier,
        ))
    return periodes


def recalculer_proposition(compteur, depuis=None, jusqu_a=None):
    """Recalcule et enregistre la proposition ; ne touche jamais aux valeurs validees."""
    proposition = sc.proposer_seuil(periodes_du_compteur(compteur), depuis=depuis, jusqu_a=jusqu_a)
    seuil = obtenir_seuil(compteur)
    seuil.fenetre_debut = depuis
    seuil.proposition_categorie = proposition.categorie
    seuil.proposition_ecart_reference = _dec(proposition.ecart_reference)
    seuil.proposition_tolerance = _dec(proposition.tolerance)
    seuil.proposition_alertes = proposition.alertes
    seuil.proposition_nb_periodes = proposition.nb_periodes_valides
    seuil.proposition_calculee_le = timezone.now()
    seuil.save()
    return seuil, proposition


@transaction.atomic
def valider_seuil(seuil, user, categorie=None, ecart_reference=None, tolerance=None,
                  plancher_m3_jour=None, commentaire=''):
    """Valide la proposition (ou une valeur corrigee) et archive l'ancienne valeur."""
    HistoriqueSeuilCompteurTete.objects.create(
        seuil=seuil,
        categorie=seuil.categorie,
        ecart_reference=seuil.ecart_reference,
        tolerance=seuil.tolerance,
        plancher_m3_jour=seuil.plancher_m3_jour,
        mode=seuil.mode,
        commentaire=seuil.commentaire,
        modifie_par=user if getattr(user, 'is_authenticated', False) else None,
    )
    seuil.categorie = categorie or seuil.proposition_categorie or seuil.categorie
    seuil.ecart_reference = ecart_reference if ecart_reference is not None else seuil.proposition_ecart_reference
    seuil.tolerance = tolerance if tolerance is not None else seuil.proposition_tolerance
    if plancher_m3_jour is not None:
        seuil.plancher_m3_jour = plancher_m3_jour
    seuil.commentaire = commentaire or ''
    seuil.mode = 'valide'
    seuil.valide_par = user if getattr(user, 'is_authenticated', False) else None
    seuil.valide_le = timezone.now()
    seuil.save()
    return seuil


def seuil_pour_classement(seuil_modele):
    """Convertit la fiche en `Seuil` du module pur (None si aucune fiche)."""
    if seuil_modele is None:
        return None
    return sc.Seuil(
        categorie=seuil_modele.categorie,
        ecart_reference=None if seuil_modele.ecart_reference is None else float(seuil_modele.ecart_reference),
        tolerance=None if seuil_modele.tolerance is None else float(seuil_modele.tolerance),
        plancher_m3_jour=float(seuil_modele.plancher_m3_jour),
        valide=seuil_modele.mode == 'valide',
    )
