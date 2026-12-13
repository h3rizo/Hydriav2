"""Activités de recouvrement forfaitaire (`activites_recouvrement`), refonte du planning.

Lot 2 : un paiement forfaitaire est relié à son activité de recouvrement (`PaiementForfaitaire.recouvrement`),
un détail comptable à son activité (`PlanningDetail.activite`).

Un collecteur absent ce jour-là (congé, repos, férié) ne peut pas être titulaire d'un travail
(table occupation, D1) : l'activité est alors créée sans titulaire, avec une note.
"""
from datetime import date as date_cls, datetime

from django.db import IntegrityError, transaction

from apps.planning.models_activites import Recouvrement
from apps.planning.services_absences import TZ, bornes_jour

TABLE = 'activites_recouvrement'


def _jour(valeur):
    if isinstance(valeur, datetime):
        return valeur.astimezone(TZ).date() if valeur.tzinfo else valeur.date()
    if isinstance(valeur, date_cls):
        return valeur
    return date_cls.fromisoformat(str(valeur)[:10])


def trouver(ouvrage_id, jour, fiche_poste, employe=None, repli='premier'):
    """Activité de recouvrement du jour pour l'ouvrage et la fiche.

    repli : 'premier' (n'importe quelle activité du jour si aucune pour l'employé) ou
    'sans_titulaire' (seulement une activité sans titulaire).
    """
    debut, fin = bornes_jour(_jour(jour))
    qs = Recouvrement.objects.filter(
        ouvrage_id=ouvrage_id, fiche_poste=fiche_poste, date_debut__gte=debut, date_debut__lt=fin,
    ).order_by('created_at', 'date_debut')
    if employe is not None:
        trouve = qs.filter(employe=employe).first()
        if trouve is not None:
            return trouve
        return qs.filter(employe__isnull=True).first() if repli == 'sans_titulaire' else qs.first()
    return qs.first()


def creer(ouvrage, jour, fiche_poste, employe=None, *, remarque=None, statut='en_cours', est_validee=False):
    debut, fin = bornes_jour(_jour(jour))
    champs = dict(date_debut=debut, date_fin=fin, ouvrage=ouvrage, fiche_poste=fiche_poste,
                  type_activite=getattr(fiche_poste, 'type_activites', None), statut=statut,
                  est_validee=est_validee, remarque=remarque)
    try:
        with transaction.atomic():
            return Recouvrement.objects.create(employe=employe, **champs)
    except IntegrityError:
        if employe is None:
            raise
    # Collecteur absent ce jour : activité sans titulaire (occupation, D1).
    nom = getattr(employe, 'surnom', None) or getattr(employe, 'nom', None) or str(employe.pk)
    note = f"Collecteur {nom} absent ce jour (congé, repos ou férié) : non inscrit comme titulaire."
    champs['remarque'] = f"{remarque}\n{note}" if remarque else note
    return Recouvrement.objects.create(employe=None, **champs)


def recouvrement_du_jour(point_eau, jour, fiche_poste, employe=None, *, reutiliser=True, repli='premier',
                        completer=True, remarque=None, statut='en_cours', est_validee=False):
    """(activité Recouvrement, créée) pour la collecte du jour sur l'ouvrage du point d'eau.

    completer : renseigne le titulaire et le type d'activité d'une activité trouvée qui n'en a pas.
    """
    if fiche_poste is None:
        raise ValueError("La fiche de poste 'Collecte des paiements forfaitaires' est introuvable.")
    ouvrage = point_eau.ouvrage
    activite = trouver(ouvrage.pk, jour, fiche_poste, employe, repli) if reutiliser else None
    if activite is not None:
        if completer:
            champs = []
            if not activite.type_activite_id and getattr(fiche_poste, 'type_activites_id', None):
                activite.type_activite_id = fiche_poste.type_activites_id
                champs.append('type_activite')
            if not activite.employe_id and employe is not None:
                activite.employe = employe
                champs.append('employe')
            if champs:
                try:
                    with transaction.atomic():
                        activite.save(update_fields=champs + ['updated_at'])
                except IntegrityError:
                    # collecteur absent ce jour : on garde l'activité sans titulaire
                    activite.refresh_from_db()
        return activite, False
    if remarque is None:
        remarque = f"Collecte des paiements forfaitaires (PE: {point_eau.code_point_eau or point_eau.id})"
    return creer(ouvrage, jour, fiche_poste, employe, remarque=remarque, statut=statut, est_validee=est_validee), True


def rattacher_paiement(paiement, activite):
    """Relie le paiement à l'activité de recouvrement."""
    paiement.recouvrement = activite


def liens_detail(activite):
    """Champs de création d'un PlanningDetail rattaché à l'activité (aucun lien si activité absente)."""
    return {'activite_id': getattr(activite, 'id', None)}


def jour_activite(activite):
    """Date (Madagascar) de l'activité, ou None."""
    debut = getattr(activite, 'date_debut', None)
    return _jour(debut) if debut else None


def valider(activite):
    """Marque l'activité de recouvrement validée (statut « en_cours » si vide). Renvoie True si modifiée.

    Accepte aussi un identifiant d'activité ou un objet portant cet identifiant.
    """
    if activite is None:
        return False
    if not isinstance(activite, Recouvrement):
        activite = Recouvrement.objects.filter(id=getattr(activite, 'pk', activite)).first()
        if activite is None:
            return False
    champs = []
    if activite.est_validee is not True:
        activite.est_validee = True
        champs.append('est_validee')
    if not activite.statut:
        activite.statut = 'en_cours'
        champs.append('statut')
    if champs:
        activite.save(update_fields=champs + ['updated_at'])
    return bool(champs)
