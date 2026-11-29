"""
Reconnaissance des libelles des recettes DiameX (707401 volume, 748411 forfaitaire) et corrections proposees
aux operateurs.

Une ligne qui ne peut pas etre liee a sa facture (voir `liaison_libelle`) doit dire A L'OPERATEUR QUOI CORRIGER :
le format attendu, ce qui ne va pas dans le libelle, et - quand les donnees le permettent - le libelle corrige
pret a recopier (nom exact de l'ouvrage, IDXls du point d'eau dont la facture a le bon montant).

Formats conformes :

* 707401 : ``Paiement au volume <Ouvrage> 01/<MM>/<AAAA> (<IDXls>)`` (date complete JJ/MM/AAAA : la forme
  MM/AAAA seule n'est pas lue par l'extracteur pour un paiement simple)
* 748411 : ``Paiement forfaitaire <Ouvrage> (<IDXls>)`` (forme courte, ex. « Paiement forfaitaire Ambodimanga II
  Ampasina Maningory (3) ») ou ``Paiement forfaitaire_U_<Quantite>_<Tarif>_<Ouvrage> (<IDXls>)``.

Lecture seule : ce module ne modifie rien.
"""
from datetime import date
from itertools import combinations

from dateutil.relativedelta import relativedelta

from . import liaison_libelle as L
from .charte_verification import verifier_charte_compte

CHARTE = {L.COMPTE_VOLUME: 'paiement_volume', L.COMPTE_FORFAIT: 'paiement_forfaitaire'}

FORMATS_ATTENDUS = {
    L.COMPTE_VOLUME: [
        "Paiement au volume <Ouvrage> 01/<MM>/<AAAA> (<IDXls>)",
    ],
    L.COMPTE_FORFAIT: [
        "Paiement forfaitaire <Ouvrage> (<IDXls>)",
        "Paiement forfaitaire_U_<Quantite>_<Tarif>_<Ouvrage> (<IDXls>)",
    ],
}

MAX_SUGGESTIONS = 3
MAX_CANDIDATS_SOMME = 14  # au-dela, la recherche de sous-ensembles devient trop longue


def _ouvrage_et_mois(entry):
    """(ouvrage, mois de facture, annee) lus dans le libelle, par la reconnaissance habituelle (tolerante)."""
    from .extracteurs_description import (
        extraire_ouvrage_et_mois_generique, extraire_ouvrage_paiement_forfaitaire)

    description = entry.description or ''
    if entry.compte_code == L.COMPTE_FORFAIT:
        extraction = extraire_ouvrage_paiement_forfaitaire(description)
        return extraction.get('ouvrage_obj'), None, None
    extraction = extraire_ouvrage_et_mois_generique(description, L.COMPTE_VOLUME)
    if isinstance(extraction, list):
        extraction = next((e for e in extraction if e.get('ouvrage_obj')), extraction[0] if extraction else {})
    extraction = extraction or {}
    return extraction.get('ouvrage_obj'), extraction.get('mois'), extraction.get('annee')


def _fenetre_releve(mois, annee):
    """Le libelle donne le mois de FACTURE ; le releve date du mois precedent."""
    debut = date(int(annee), int(mois), 1) - relativedelta(months=1)
    return debut, debut + relativedelta(months=1)


def _facture_ouverte(modele_cible):
    return not (modele_cible.numeroDiameX and modele_cible.baseDiameX)


def _factures_ouvertes(entry, ouvrage, mois, annee):
    """Factures non pointees de l'ouvrage (une par point d'eau) : [{'idxls','abonne','montant'}]."""
    from apps.billing.models import PaiementForfaitaire, Releve

    if ouvrage is None:
        return []
    lignes = []
    if entry.compte_code == L.COMPTE_FORFAIT:
        for paiement in PaiementForfaitaire.objects.filter(point_eau__ouvrage=ouvrage).select_related('point_eau'):
            if _facture_ouverte(paiement):
                lignes.append({'idxls': paiement.point_eau.idxls, 'abonne': paiement.point_eau.nomabonne or '',
                               'montant': L._montant(paiement.montant), 'date': paiement.date_facture})
        return lignes
    if not mois or not annee:
        return []
    debut, fin = _fenetre_releve(mois, annee)
    for releve in Releve.objects.filter(
            point_eau__ouvrage=ouvrage, datereleve__gte=debut, datereleve__lt=fin).select_related('point_eau'):
        if _facture_ouverte(releve) and not releve.lignes_pointage.exists():
            lignes.append({'idxls': releve.point_eau.idxls, 'abonne': releve.point_eau.nomabonne or '',
                           'montant': L._montant(releve.montant), 'date': releve.datereleve})
    return lignes


def _libelle(entry, ouvrage, mois, annee, idxls):
    nom = ouvrage.nom_ouvrage
    if entry.compte_code == L.COMPTE_FORFAIT:
        return f"Paiement forfaitaire {nom} ({idxls})"
    # Date complete : l'extracteur ne lit pas « MM/AAAA » seul pour un paiement simple.
    periode = f"01/{int(mois):02d}/{int(annee)}" if mois and annee else "01/MM/AAAA"
    return f"Paiement au volume {nom} {periode} ({idxls})"


def reconnaitre(entry):
    """Etat de reconnaissance du libelle : conformite a la charte, ouvrage, mois, IDXls."""
    compte = entry.compte_code
    charte = verifier_charte_compte(entry.description, CHARTE.get(compte, ''), compte) if compte in CHARTE else {
        'conforme': False, 'erreurs': ['Compte hors perimetre'], 'details': {}}
    genre, idxls = L.lire_idxls_libelle(entry.description)
    ouvrage, mois, annee = _ouvrage_et_mois(entry) if compte in CHARTE else (None, None, None)
    return {
        'compte': compte,
        'conforme_charte': bool(charte['conforme']),
        'erreurs_charte': list(charte['erreurs']),
        'genre_idxls': genre,
        'idxls': idxls,
        'ouvrage': ouvrage,
        'ouvrage_nomme_exactement': bool(ouvrage and L._ouvrage_nomme_dans_libelle(entry.description or '', ouvrage)),
        'mois': mois,
        'annee': annee,
        'formats_attendus': FORMATS_ATTENDUS.get(compte, []),
    }


def _cle_idxls(idxls):
    return (0, int(idxls)) if str(idxls).isdigit() else (1, 0)


def _sous_ensembles(par_idxls, recu):
    """Jusqu'a 3 listes d'IDXls (2 a 8) dont les factures ouvertes totalisent EXACTEMENT `recu`."""
    items = sorted(((i, f['montant']) for i, f in par_idxls.items() if f['montant'] > 0),
                   key=lambda it: _cle_idxls(it[0]))[:MAX_CANDIDATS_SOMME]
    trouves = []
    for taille in range(2, min(len(items), 8) + 1):
        for combo in combinations(items, taille):
            if abs(sum(m for _, m in combo) - recu) <= L.TOLERANCE:
                trouves.append([i for i, _ in combo])
                if len(trouves) >= MAX_SUGGESTIONS:
                    return trouves
    return trouves


def _aide_volume_multiple(aide, liste, par_idxls, recu, suggestion):
    """Volume « (1;2;3) » : etat de chaque IDXls et, si la somme ne tombe pas juste, une liste qui tombe juste."""
    total = 0
    for idx in liste:
        f = par_idxls.get(idx)
        if f is None:
            aide['details'].append(f"IDXls {idx} : aucune facture ouverte ce mois (releve absent, deja pointe ou coupe)")
            continue
        total += f['montant']
        aide['details'].append(f"IDXls {idx} : facture ouverte de {f['montant']} Ar" + (f" ({f['abonne']})" if f['abonne'] else ''))
    if all(idx in par_idxls for idx in liste) and abs(total - recu) <= L.TOLERANCE:
        aide['details'].append("La somme des factures correspond au montant de la ligne : le probleme est ailleurs (voir le motif).")
        return
    aide['details'].append(f"Somme des factures ouvertes de la liste : {total} Ar ; montant de la ligne : {recu} Ar")
    dans_la_liste = {i: f for i, f in par_idxls.items() if i in liste}
    vus = []
    for source, pourquoi in ((dans_la_liste, "Parmi vos IDXls, ces factures ouvertes totalisent exactement {recu} Ar"),
                             (par_idxls, "Parmi les factures ouvertes de l'ouvrage, ces IDXls totalisent exactement {recu} Ar")):
        for combo in _sous_ensembles(source, recu):
            if combo not in vus and len(aide['suggestions']) < MAX_SUGGESTIONS:
                vus.append(combo)
                aide['suggestions'].append(suggestion(';'.join(combo), pourquoi.format(recu=recu)))


def proposer_libelles(entry):
    """Corrections a faire sur une ligne : erreurs, formats attendus et libelles proposes (prets a recopier).

    Renvoie ``{'erreurs': [...], 'formats_attendus': [...], 'suggestions': [{'libelle','montant','pourquoi'}],
    'details': [...], 'ouvrage': str | None}``. Ne leve jamais pour une ligne mal formee.
    """
    rec = reconnaitre(entry)
    erreurs = list(rec['erreurs_charte'])
    if entry.compte_code == L.COMPTE_VOLUME and L.date_mois_annee_seule(entry.description):
        erreurs.append("Date au format MM/AAAA non lue pour un paiement simple : ecrire la date complete, "
                       "par exemple 01/MM/AAAA")
    aide = {'erreurs': erreurs, 'formats_attendus': rec['formats_attendus'], 'suggestions': [], 'details': [],
            'ouvrage': rec['ouvrage'].nom_ouvrage if rec['ouvrage'] else None}
    ouvrage = rec['ouvrage']
    if ouvrage is None:
        return aide

    recu = L._montant(entry.montant_in)
    mois, annee = rec['mois'], rec['annee']
    ouvertes = _factures_ouvertes(entry, ouvrage, mois, annee)
    par_idxls = {str(f['idxls']).strip(): f for f in ouvertes if f['idxls']}

    def suggestion(idxls, pourquoi, montant=None):
        return {'libelle': _libelle(entry, ouvrage, mois, annee, idxls), 'montant': montant, 'pourquoi': pourquoi}

    if rec['genre_idxls'] == 'multiple' and entry.compte_code == L.COMPTE_VOLUME:
        _aide_volume_multiple(aide, rec['idxls'], par_idxls, recu, suggestion)
        return aide

    if rec['genre_idxls'] == 'multiple':
        # Forfaitaire : une ligne par facture : on propose chaque ligne avec le montant de sa facture.
        for idx in rec['idxls']:
            facture = par_idxls.get(idx)
            pourquoi = (f"Ligne separee pour l'IDXls {idx}" + (f" ({facture['abonne']})" if facture and facture['abonne'] else ''))
            aide['suggestions'].append(suggestion(idx, pourquoi, facture['montant'] if facture else None))
        return aide

    if rec['genre_idxls'] == 'unique':
        if not rec['ouvrage_nomme_exactement']:
            aide['suggestions'].append(suggestion(
                rec['idxls'], f"Ecrire le nom exact de l'ouvrage : « {ouvrage.nom_ouvrage} » (ou ajouter un alias)"))
            return aide
        facture = par_idxls.get(rec['idxls'])
        if facture is None or abs(facture['montant'] - recu) > L.TOLERANCE:
            # Le libelle est bien forme mais ne correspond a aucune facture ouverte de ce montant : autres IDXls ?
            for idx, f in par_idxls.items():
                if abs(f['montant'] - recu) <= L.TOLERANCE and len(aide['suggestions']) < MAX_SUGGESTIONS:
                    aide['suggestions'].append(suggestion(
                        idx, f"La facture ouverte de {f['montant']} Ar est celle de l'IDXls {idx}"
                             + (f" ({f['abonne']})" if f['abonne'] else ''), f['montant']))
        return aide

    # Pas d'IDXls : on propose ceux dont la facture ouverte a exactement le montant de la ligne.
    exacts = [(idx, f) for idx, f in par_idxls.items() if abs(f['montant'] - recu) <= L.TOLERANCE]
    for idx, f in exacts[:MAX_SUGGESTIONS]:
        aide['suggestions'].append(suggestion(
            idx, f"Facture ouverte de {f['montant']} Ar : IDXls {idx}" + (f" ({f['abonne']})" if f['abonne'] else ''),
            f['montant']))
    if not exacts and entry.compte_code == L.COMPTE_VOLUME:
        for combo in _sous_ensembles(par_idxls, recu):
            aide['suggestions'].append(suggestion(
                ';'.join(combo), f"Les factures ouvertes des IDXls {', '.join(combo)} totalisent exactement {recu} Ar"))
    if not aide['suggestions']:
        aide['suggestions'].append(suggestion(
            '<IDXls>', "Ajouter l'IDXls du point d'eau payeur entre parentheses, en fin de libelle"))
    return aide
