"""
Liaison automatique d'une ecriture DiameX a UNE facture, deduite du libelle.

Principe : l'admin saisit une ligne par facture et ajoute en fin de libelle, entre parentheses, l'IDXls du point
d'eau, par exemple ``Paiement au volume Anjahambe 03/2025 (40)``. Hydria retrouve alors la facture sans pointage :

* volume (707401)    : ouvrage + mois du libelle (mois de FACTURE = mois du releve + 1) + IDXls -> releve ;
* forfaitaire (748411) : ouvrage + IDXls -> paiement forfaitaire non pointe de meme montant.

La liaison ecrit le couple (numeroDiameX, baseDiameX) de l'ecriture sur la facture, exactement comme un pointage
manuel : tout le code qui teste « paye = numeroDiameX renseigne » continue de fonctionner.

Regles de perimetre (decision utilisateur, 2026-11-08) :

* les ecritures anterieures a ``LIAISON_LIBELLE_DATE_DEBUT`` et celles deja pointees ne sont jamais touchees ;
* l'ancien procede (pointage manuel) n'est conserve QUE pour les volumetriques d'un ouvrage de
  ``LIAISON_LIBELLE_SEUIL_POINTS_EAU`` points d'eau ou plus, pour les lignes SANS IDXls ;
* volume (707401) : une ligne peut regler PLUSIEURS factures avec une liste d'IDXls en fin de libelle, par exemple
  ``Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3;4;5;6;7)``. Tout ou rien : les releves de ces points d'eau
  pour le mois doivent exister, etre libres, et leur SOMME egaler le montant de la ligne ; sinon la ligne devient
  une incoherence qui liste chaque IDXls en cause. Le forfaitaire reste « une ligne = une facture » ;
* partout ailleurs (forfaitaire, volumetrique d'un ouvrage de moins de 20 points d'eau), une ligne qui ne peut pas
  etre liee devient une incoherence a corriger par un operateur (``LiaisonLibelleDiameX``).
"""
import hashlib
import logging
import re
from datetime import date
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

COMPTE_VOLUME = '707401'
COMPTE_FORFAIT = '748411'
TOLERANCE = Decimal('0.01')

# Resultats de `resoudre`
LIEE = 'liee'
INCOHERENCE = 'incoherence'
IGNOREE = 'ignoree'  # ancien procede : on ne touche pas

MOTIFS = {
    'ouvrage_introuvable': "Ouvrage non reconnu dans le libelle",
    'ouvrage_ambigu': "Nom d'ouvrage incomplet : utiliser le nom exact ou un alias de l'ouvrage",
    'idxls_absent': "IDXls absent du libelle (entre parentheses, en fin de ligne)",
    'plusieurs_factures': "Une ligne pour plusieurs factures non acceptee ici (forfaitaire, ou paiements par mois avec montants)",
    'idxls_inconnu': "IDXls introuvable dans cet ouvrage",
    'idxls_double': "IDXls present plusieurs fois dans cet ouvrage",
    'date_absente': "Mois de paiement non lisible dans le libelle",
    'aucune_facture': "Aucune facture attendue pour ce point d'eau a cette date",
    'facture_ambigue': "Plusieurs factures possibles pour ce point d'eau",
    'montant_different': "Montant different de la facture",
    'point_coupe': "Releve marque coupe : point d'eau a enregistrer comme coupe ?",
    'deja_pointe': "La facture est deja pointee sur une autre ecriture",
}


def date_debut():
    return getattr(settings, 'LIAISON_LIBELLE_DATE_DEBUT', date(2026, 10, 1))


def seuil_points_eau():
    return getattr(settings, 'LIAISON_LIBELLE_SEUIL_POINTS_EAU', 20)


def lire_idxls_libelle(description):
    """Lit le suffixe ``(40)`` / ``(40;90)`` d'un libelle.

    Renvoie ``('unique', '40')``, ``('multiple', ['40', '90'])`` ou ``('aucun', None)``.
    """
    texte = re.sub(r'\s*\[.*?\]\s*$', '', str(description or '')).strip()
    match = re.search(r'\(([^()]*)\)\s*$', texte)
    if not match:
        return 'aucun', None
    parts = [p.strip() for p in match.group(1).split(';') if p.strip()]
    if not parts or not all(p.isdigit() for p in parts):
        return 'aucun', None
    if len(parts) == 1:
        return 'unique', parts[0]
    return 'multiple', parts


def date_mois_annee_seule(description):
    """Vrai si le libelle porte une date « MM/AAAA » mais aucune date complete JJ/MM/AAAA.

    L'extracteur ne lit pas « MM/AAAA » seul pour un paiement volume simple (il lit JJ/MM/AAAA ou « AAAA MM ») :
    la charte l'accepte pourtant. On le signale a l'operateur plutot que de dire « ouvrage non reconnu ».
    """
    texte = re.sub(r'\s*\([^()]*\)\s*$', '', re.sub(r'\s*\[.*?\]\s*$', '', str(description or ''))).strip()
    if re.search(r'\d{2}/\d{2}/\d{2,4}', texte):
        return False
    return bool(re.search(r'(?<![\d/])\d{2}/\d{4}(?!\d)', texte))


def _montant(valeur):
    try:
        return Decimal(str(valeur or 0))
    except Exception:
        return Decimal('0')


def _resultat(statut, motif='', detail='', cible_type='', cible=None):
    return {'statut': statut, 'motif': motif, 'detail': detail or MOTIFS.get(motif, ''),
            'cible_type': cible_type, 'cible': cible}


def _incoherence(motif, detail=''):
    return _resultat(INCOHERENCE, motif, detail)


def _paire(entry):
    if entry.id_access is None or not str(entry.prog or '').strip():
        return None
    return str(entry.id_access).strip(), str(entry.prog).strip()


def ecriture_deja_pointee(entry):
    """Vrai si l'ecriture sert deja de pointage (ancien procede) : on n'y touche pas."""
    from apps.billing.models import PaiementForfaitaire, PointageReleveLigne, Releve

    paire = _paire(entry)
    if not paire:
        return False
    numero, base = paire
    return (
        Releve.objects.filter(numeroDiameX=numero, baseDiameX=base).exists()
        or PaiementForfaitaire.objects.filter(numeroDiameX=numero, baseDiameX=base).exists()
        or PointageReleveLigne.objects.filter(numeroDiameX=numero, baseDiameX=base).exists()
    )


def _est_gros_ouvrage(ouvrage):
    from apps.billing.models import PointEau

    return PointEau.objects.filter(ouvrage=ouvrage).count() >= seuil_points_eau()


def _ouvrage_nomme_dans_libelle(description, ouvrage):
    """Vrai si le libelle contient le nom officiel de l'ouvrage ou l'un de ses alias (casse et espaces ignores).

    Le reste de l'application retrouve un ouvrage par ressemblance (« Ambodimanga II » -> le premier des douze
    ouvrages dont le nom contient ce texte). C'est acceptable pour lire une statistique, pas pour POSER un pointage :
    ici on exige que le libelle designe l'ouvrage sans ambiguite.
    """
    from apps.organization.models import OuvrageAlias, normaliser_alias_ouvrage

    texte = normaliser_alias_ouvrage(description)
    nom = normaliser_alias_ouvrage(ouvrage.nom_ouvrage)
    if nom and nom in texte:
        return True
    cles = OuvrageAlias.objects.filter(ouvrage=ouvrage).values_list('alias_normalise', flat=True)
    return any(cle and cle in texte for cle in cles)


def _ouvrage_ambigu(ouvrage):
    return _incoherence(
        'ouvrage_ambigu',
        f"Le libelle ne contient ni le nom exact de l'ouvrage « {ouvrage.nom_ouvrage} » ni un de ses alias : "
        f"rapprochement par ressemblance seulement")


def _point_eau(ouvrage, idxls):
    from apps.accounting.extracteurs_description import _trouver_point_eau_bp

    point, nombre = _trouver_point_eau_bp(ouvrage, idxls)
    if point:
        return point, None
    if nombre == 0:
        return None, _incoherence('idxls_inconnu', f"IDXls {idxls} introuvable dans {ouvrage.nom_ouvrage}")
    return None, _incoherence('idxls_double', f"IDXls {idxls} present {nombre} fois dans {ouvrage.nom_ouvrage}")


def _fenetre_releve(extraction):
    """Le libelle donne le mois de FACTURE ; le releve date du mois precedent. (debut, fin) ou (None, None)."""
    mois, annee = extraction.get('mois'), extraction.get('annee')
    if not mois or not annee:
        return None, None
    debut = date(int(annee), int(mois), 1) - relativedelta(months=1)
    return debut, debut + relativedelta(months=1)


def _resoudre_volume(entry):
    from apps.accounting.extracteurs_description import (
        est_paiement_volume_multi, extraire_ouvrage_et_mois_generique)
    from apps.billing.models import Releve

    description = entry.description or ''
    genre, idxls = lire_idxls_libelle(description)
    # « Paiement ... 12/2025 41400; 01/2025 24200 » : des mois avec montants, c'est l'ancien procede.
    par_mois_et_montants = est_paiement_volume_multi(description)

    extraction = extraire_ouvrage_et_mois_generique(description, COMPTE_VOLUME)
    if isinstance(extraction, list):
        extraction = next((e for e in extraction if e.get('ouvrage_obj')), extraction[0] if extraction else {})
    ouvrage = (extraction or {}).get('ouvrage_obj')
    if not ouvrage:
        if date_mois_annee_seule(description):
            return _incoherence(
                'date_absente', "Date au format MM/AAAA non lue pour un paiement simple : "
                                "ecrire la date complete, par exemple 01/MM/AAAA")
        return _incoherence('ouvrage_introuvable')

    ancien_autorise = _est_gros_ouvrage(ouvrage)
    if par_mois_et_montants:
        return _resultat(IGNOREE) if ancien_autorise else _incoherence('plusieurs_factures')
    if genre == 'aucun':
        return _resultat(IGNOREE) if ancien_autorise else _incoherence('idxls_absent')
    if not _ouvrage_nomme_dans_libelle(description, ouvrage):
        return _ouvrage_ambigu(ouvrage)
    if genre == 'multiple':
        return _resoudre_volume_multiple(entry, ouvrage, extraction, idxls)

    point, erreur = _point_eau(ouvrage, idxls)
    if erreur:
        return erreur

    debut, fin = _fenetre_releve(extraction)
    if debut is None:
        return _incoherence('date_absente')
    releves = list(Releve.objects.filter(point_eau=point, datereleve__gte=debut, datereleve__lt=fin))
    if not releves:
        return _incoherence(
            'aucune_facture', f"Pas de releve de {debut:%m/%Y} pour {point.nomabonne or point.idxls} "
                              f"(IDXls {idxls}) : date changee ou point d'eau coupe ?")
    if len(releves) > 1:
        return _incoherence('facture_ambigue', f"{len(releves)} releves en {debut:%m/%Y} pour l'IDXls {idxls}")

    releve = releves[0]
    if 'coup' in str(releve.remarque or '').lower():
        return _incoherence('point_coupe', f"Releve {debut:%m/%Y} de l'IDXls {idxls} : {releve.remarque}")
    if (releve.numeroDiameX and releve.baseDiameX) or releve.lignes_pointage.exists():
        return _incoherence('deja_pointe', f"Releve {debut:%m/%Y} de l'IDXls {idxls} deja pointe")
    attendu, recu = _montant(releve.montant), _montant(entry.montant_in)
    if abs(attendu - recu) > TOLERANCE:
        return _incoherence('montant_different', f"Ligne {recu} Ar, facture {attendu} Ar (IDXls {idxls}, {debut:%m/%Y})")
    return _resultat(LIEE, cible_type='releve', cible=releve)


def _resoudre_volume_multiple(entry, ouvrage, extraction, idxls_liste):
    """Une ligne, plusieurs factures : ``(1;2;3)``. Tout ou rien, somme des factures = montant de la ligne."""
    from apps.billing.models import Releve

    debut, fin = _fenetre_releve(extraction)
    if debut is None:
        return _incoherence('date_absente')
    repetes = sorted({i for i in idxls_liste if idxls_liste.count(i) > 1}, key=int)
    if repetes:
        return _incoherence('idxls_double', f"IDXls repete dans le libelle : {', '.join(repetes)}")

    recu = _montant(entry.montant_in)
    cibles, montants, problemes = [], [], []
    for idxls in idxls_liste:
        point, erreur = _point_eau(ouvrage, idxls)
        if erreur:
            problemes.append((erreur['motif'], erreur['detail']))
            continue
        releves = list(Releve.objects.filter(point_eau=point, datereleve__gte=debut, datereleve__lt=fin))
        if not releves:
            problemes.append(('aucune_facture', f"IDXls {idxls} ({point.nomabonne or '-'}) : pas de releve de {debut:%m/%Y}"))
            continue
        if len(releves) > 1:
            problemes.append(('facture_ambigue', f"IDXls {idxls} : {len(releves)} releves en {debut:%m/%Y}"))
            continue
        releve = releves[0]
        if 'coup' in str(releve.remarque or '').lower():
            problemes.append(('point_coupe', f"IDXls {idxls} : {releve.remarque}"))
            continue
        if (releve.numeroDiameX and releve.baseDiameX) or releve.lignes_pointage.exists():
            problemes.append(('deja_pointe', f"IDXls {idxls} : releve de {debut:%m/%Y} deja pointe"))
            continue
        cibles.append(releve)
        montants.append((idxls, _montant(releve.montant)))

    if problemes:
        detail = f"{len(problemes)} IDXls sur {len(idxls_liste)} en erreur : " + ' ; '.join(d for _, d in problemes)
        return _incoherence(problemes[0][0], detail)

    total = sum((m for _, m in montants), Decimal('0'))
    if abs(total - recu) > TOLERANCE:
        liste = ', '.join(f"{i}: {m}" for i, m in montants[:12])
        return _incoherence(
            'montant_different',
            f"Ligne {recu} Ar, somme des {len(cibles)} factures {total} Ar (ecart {recu - total} Ar) - {liste}")
    return _resultat(LIEE, cible_type='releve', cible=cibles)


def _resoudre_forfaitaire(entry):
    from apps.accounting.extracteurs_description import extraire_ouvrage_paiement_forfaitaire
    from apps.billing.models import PaiementForfaitaire

    description = entry.description or ''
    genre, idxls = lire_idxls_libelle(description)
    extraction = extraire_ouvrage_paiement_forfaitaire(description)
    ouvrage = extraction.get('ouvrage_obj')
    if not ouvrage:
        return _incoherence('ouvrage_introuvable')
    # Forfaitaire : l'ancien procede n'est plus suivi.
    if genre == 'multiple':
        return _incoherence('plusieurs_factures')
    if genre == 'aucun':
        return _incoherence('idxls_absent')
    if not _ouvrage_nomme_dans_libelle(description, ouvrage):
        return _ouvrage_ambigu(ouvrage)

    point, erreur = _point_eau(ouvrage, idxls)
    if erreur:
        return erreur

    recu = _montant(entry.montant_in)
    ouvertes = [p for p in PaiementForfaitaire.objects.filter(point_eau=point)
                if not (p.numeroDiameX and p.baseDiameX)]
    candidates = [p for p in ouvertes if abs(_montant(p.montant) - recu) <= TOLERANCE]
    if len(candidates) == 1:
        return _resultat(LIEE, cible_type='forfaitaire', cible=candidates[0])
    if len(candidates) > 1:
        return _incoherence('facture_ambigue', f"{len(candidates)} paiements forfaitaires de {recu} Ar ouverts (IDXls {idxls})")
    if ouvertes:
        montants = ', '.join(str(_montant(p.montant)) for p in ouvertes[:4])
        return _incoherence('montant_different', f"Ligne {recu} Ar, factures ouvertes : {montants} Ar (IDXls {idxls})")
    return _incoherence('aucune_facture', f"Aucun paiement forfaitaire ouvert pour l'IDXls {idxls}")


def resoudre(entry):
    """Evalue une ecriture sans rien ecrire. Renvoie un dict (voir `_resultat`)."""
    if entry.compte_code not in (COMPTE_VOLUME, COMPTE_FORFAIT):
        return _resultat(IGNOREE)
    if not _paire(entry) or _montant(entry.montant_in) <= 0:
        return _resultat(IGNOREE)
    if ecriture_deja_pointee(entry):
        return _resultat(IGNOREE)
    if entry.compte_code == COMPTE_VOLUME:
        return _resoudre_volume(entry)
    return _resoudre_forfaitaire(entry)


def _liste_cibles(resultat):
    cible = resultat.get('cible')
    if cible is None:
        return []
    return list(cible) if isinstance(cible, (list, tuple)) else [cible]


class _DejaPointee(Exception):
    """Une facture a ete prise entre l'evaluation et l'ecriture : on annule tout."""


def _ecrire_pointage(entry, resultat):
    """Recopie (id_access, prog) sur la ou les factures ; tout ou rien. False si une facture a ete prise.

    On verrouille et on controle TOUTES les factures avant d'en ecrire une seule : jamais de pointage partiel.
    """
    cibles = _liste_cibles(resultat)
    numero, base = _paire(entry)
    try:
        with transaction.atomic():
            verrouillees = []
            for cible in cibles:
                courant = type(cible).objects.select_for_update().get(pk=cible.pk)
                if courant.numeroDiameX and courant.baseDiameX:
                    raise _DejaPointee()
                verrouillees.append(courant)
            for courant in verrouillees:
                courant.numeroDiameX = numero
                courant.baseDiameX = base
                courant.save(update_fields=['numeroDiameX', 'baseDiameX'])
    except _DejaPointee:
        return False
    return True


def empreinte_ecriture(entry):
    """Empreinte de ce qui determine la liaison : libelle, montant, date, compte et couple de pointage.

    Elle est memorisee au moment de la liaison ; si elle change ensuite (libelle corrige dans Hydria, reimport...),
    la ligne doit etre reprise pour etre repointee sur la bonne facture.
    """
    brut = '|'.join(str(valeur if valeur is not None else '') for valeur in (
        entry.compte_code, entry.id_access, entry.prog, entry.date_m, entry.montant_in, entry.description))
    return hashlib.sha256(brut.encode('utf-8')).hexdigest()


def _charger_cible(liaison):
    from apps.billing.models import PaiementForfaitaire, Releve

    modele = {'releve': Releve, 'forfaitaire': PaiementForfaitaire}.get(liaison.cible_type)
    return modele, liaison.cible_id


def _cibles_de(liaison):
    """Identifiants des factures liees : `cibles` (une ou plusieurs), sinon l'ancien `cible_id` unique."""
    ids = [str(i) for i in (getattr(liaison, 'cibles', None) or [])]
    if not ids and liaison.cible_id:
        ids = [str(liaison.cible_id)]
    return ids


def delier(liaison):
    """Retire des anciennes factures le pointage pose par cette liaison. True si au moins une a ete liberee.

    Garde-fous : on ne touche a une facture que si elle porte encore EXACTEMENT le couple pose par la liaison
    (un operateur qui l'aurait repointee a la main entre-temps n'est pas defait), et jamais si elle est pointee
    sur plusieurs ecritures.
    """
    modele, _ = _charger_cible(liaison)
    ids = _cibles_de(liaison)
    if modele is None or not ids or not liaison.numero_lie or not liaison.base_lie:
        return False
    libere = False
    with transaction.atomic():
        for cible_id in ids:
            courant = modele.objects.select_for_update().filter(pk=cible_id).first()
            if courant is None:
                continue
            if (str(courant.numeroDiameX or '').strip() != liaison.numero_lie
                    or str(courant.baseDiameX or '').strip() != liaison.base_lie):
                continue
            if hasattr(courant, 'lignes_pointage') and courant.lignes_pointage.exists():
                continue
            courant.numeroDiameX = None
            courant.baseDiameX = None
            courant.save(update_fields=['numeroDiameX', 'baseDiameX'])
            libere = True
    return libere


def traiter(ecritures, appliquer=False):
    """Traite des ecritures. Sans `appliquer`, simule seulement (rien n'est ecrit, rien n'est enregistre).

    Une ecriture deja liee dont l'empreinte a change (libelle, montant, date...) est d'abord DELIEE de son
    ancienne ou de ses anciennes factures, puis re-evaluee comme une ecriture neuve : repointee, ou placee en
    incoherence si elle ne se lie plus.

    Renvoie ``{'liee': n, 'incoherence': n, 'ignoree': n, 'resolue': n, 'deliee': n,
    'nouvelles_incoherences': [(entry, resultat), ...], 'lignes': [(entry, resultat), ...]}``. Une incoherence est
    « nouvelle » si elle n'etait pas deja enregistree a l'identique (a signaler a l'import).
    """
    if appliquer:
        # Import tardif : la simulation ne depend pas de la table des liaisons (migrations 0043 a 0045).
        from apps.accounting.models import LiaisonLibelleDiameX

    bilan = {LIEE: 0, INCOHERENCE: 0, IGNOREE: 0, 'resolue': 0, 'deliee': 0,
             'nouvelles_incoherences': [], 'lignes': []}
    for entry in ecritures:
        existante = LiaisonLibelleDiameX.objects.filter(ecriture=entry).first() if appliquer else None
        modifiee = bool(existante and existante.statut == LIEE and existante.empreinte
                        and existante.empreinte != empreinte_ecriture(entry))
        with transaction.atomic():
            if modifiee and delier(existante):
                bilan['deliee'] += 1
            resultat = resoudre(entry)
            if resultat['statut'] == LIEE and appliquer and not _ecrire_pointage(entry, resultat):
                resultat = _incoherence('deja_pointe', "Une facture a ete pointee entre-temps")
            if modifiee and resultat['statut'] == INCOHERENCE:
                resultat['detail'] = "Libelle modifie apres liaison (ancienne facture liberee). " + resultat['detail']
            bilan[resultat['statut']] += 1
            bilan['lignes'].append((entry, resultat))
            if not appliquer:
                continue

            if resultat['statut'] == IGNOREE:
                # Incoherence regularisee par un pointage manuel, ou ligne repassee a l'ancien procede
                # apres modification : la liaison automatique est refermee.
                if existante and (modifiee or (existante.statut == INCOHERENCE and ecriture_deja_pointee(entry))):
                    existante.statut = 'resolue'
                    existante.cible_type, existante.cible_id, existante.cibles = '', None, []
                    if modifiee:
                        existante.detail = "Libelle modifie : la ligne n'est plus liee automatiquement (ancien procede)."
                    existante.save()
                    bilan['resolue'] += 1
                continue
            if resultat['statut'] == INCOHERENCE and (
                    existante is None or (existante.statut, existante.motif, existante.detail)
                    != (INCOHERENCE, resultat['motif'], resultat['detail'])):
                bilan['nouvelles_incoherences'].append((entry, resultat))
            cibles = _liste_cibles(resultat)
            numero, base = _paire(entry) or ('', '')
            LiaisonLibelleDiameX.objects.update_or_create(ecriture=entry, defaults={
                'statut': resultat['statut'], 'motif': resultat['motif'], 'detail': resultat['detail'],
                'cible_type': resultat['cible_type'],
                'cible_id': cibles[0].pk if len(cibles) == 1 else None,
                'cibles': [str(c.pk) for c in cibles],
                'empreinte': empreinte_ecriture(entry),
                'numero_lie': numero if cibles else '', 'base_lie': base if cibles else '',
            })
    return bilan


def ecritures_a_traiter(depuis=None, exclure_liees=True):
    """Ecritures recentes 707401 / 748411 (les incoherences sont reevaluees a chaque passage).

    `exclure_liees` n'est qu'une optimisation : une ecriture deja liee est de toute facon ignoree, car elle est
    pointee. La simulation s'en passe donc (elle ne necessite pas la table des liaisons).
    """
    from apps.accounting.models import BaseDiameX

    qs = BaseDiameX.objects.filter(
        compte_code__in=(COMPTE_VOLUME, COMPTE_FORFAIT), date_m__gte=depuis or date_debut(), montant_in__gt=0)
    if exclure_liees:
        qs = qs.exclude(liaison_libelle__statut='liee')
    return qs.order_by('date_m', 'id')


def ecritures_liees_modifiees():
    """Ecritures deja liees dont le libelle, le montant ou la date a change depuis la liaison."""
    from apps.accounting.models import LiaisonLibelleDiameX

    modifiees = []
    for liaison in LiaisonLibelleDiameX.objects.filter(statut=LIEE).select_related('ecriture'):
        if liaison.empreinte and liaison.empreinte != empreinte_ecriture(liaison.ecriture):
            modifiees.append(liaison.ecriture)
    return modifiees


def _message_import(resume):
    """Phrase affichee a l'operateur (reponse de l'import, ajoutee au message du script d'import du PC)."""
    parties = [f"{resume[LIEE]} ligne(s) liee(s) automatiquement"]
    if resume.get('nouvelles'):
        parties.append(f"{resume['nouvelles']} NOUVELLE(S) INCOHERENCE(S) A CORRIGER")
    elif resume[INCOHERENCE]:
        parties.append(f"{resume[INCOHERENCE]} incoherence(s) deja signalee(s)")
    suite = " - voir Comptabilite > Incoherences de liaison" if resume[INCOHERENCE] else ""
    return " | Liaison par libelle : " + ', '.join(parties) + suite


def lier_apres_import(log=None):
    """A appeler en fin d'import DiameX : lie les nouvelles lignes et reprend celles dont le libelle a change.

    Ne leve JAMAIS : un incident ici ne doit pas faire echouer l'import. Desactivable par
    ``LIAISON_LIBELLE_APRES_IMPORT = False``. Renvoie le resume (dict) ou None si desactive. Les incoherences
    NOUVELLES (ou dont le motif a change) sont detaillees dans le resume, le journal et le message d'import.
    """
    if not getattr(settings, 'LIAISON_LIBELLE_APRES_IMPORT', True):
        return None
    try:
        ecritures = list(ecritures_a_traiter(exclure_liees=True))
        ecritures += ecritures_liees_modifiees()
        bilan = traiter(ecritures, appliquer=True)
        nouvelles = bilan.get('nouvelles_incoherences', [])
        resume = {cle: bilan[cle] for cle in (LIEE, INCOHERENCE, IGNOREE, 'resolue', 'deliee')}
        resume['nouvelles'] = len(nouvelles)
        resume['nouvelles_incoherences'] = [
            {'id_access': e.id_access, 'prog': e.prog, 'motif': r['motif'], 'detail': r['detail'],
             'libelle': (e.description or '')[:120]} for e, r in nouvelles[:20]]
        resume['message'] = _message_import(resume)
        if log:
            log(f"[OK] Liaison par libelle : {resume[LIEE]} liee(s), {resume[INCOHERENCE]} incoherence(s), "
                f"{resume['deliee']} ancienne(s) facture(s) deliee(s)")
            for e, r in nouvelles[:20]:
                log(f"[WARNING] Liaison par libelle - ligne #{e.id_access}/{e.prog} : "
                    f"{MOTIFS.get(r['motif'], r['motif'])} - {r['detail']} | {(e.description or '')[:100]}")
        return resume
    except Exception as exc:  # noqa: BLE001 - volontairement large, voir docstring
        logger.exception('[ERROR] liaison par libelle apres import')
        if log:
            log(f"[WARNING] Liaison par libelle non executee : {exc}")
        return {'erreur': str(exc), 'message': f" | Liaison par libelle NON EXECUTEE : {exc}"}
