"""Raccordement des anciens comptes (compta avant 2025) aux comptes actuels.

Une ligne par ancien numéro de compte de `EcritureHistorique`. La proposition
automatique, toujours à valider à la main :
1. le même numéro existe dans le plan actuel -> ce compte (signalé « à vérifier »
   si les libellés n'ont presque rien en commun, ex. 625193 « Indemnité Hors
   zone » devenu « Indemnité terrain Superviseur technique ») ;
2. sinon le compte actuel au libellé le plus proche parmi ceux qui partagent
   les 4, puis 3 premiers chiffres (seul candidat de la famille = proposé).
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from django.db.models import Count, Max, Min, Sum

from apps.accounting.models_historique import CorrespondanceCompteHistorique, EcritureHistorique
from apps.organization.models import Compte

# Mots qui distinguent les anciens sous-comptes (site, financeur, volet) sans
# changer la nature de la dépense : retirés avant de comparer les libellés.
_MOTS_NEUTRES = {
    "vavatenina", "vavatenia", "fenerive", "est", "tana", "pour", "la", "le", "les", "de", "des", "du", "d",
    "l", "et", "a", "au", "aux", "en", "sur", "construction", "gestion", "gestions",
    "pris", "charge", "par", "inter", "aide", "soakoja", "fanainga", "avant", "mai", "2020", "2021",
    "novembre", "mars", "association", "marcq", "madagascar", "epi", "a2m", "reseaux", "reseau",
    "ouvrages", "ouvrage", "d'ouvrages", "brute", "patronale",
}
SEUIL_PROPOSITION = 0.45
SEUIL_MEME_NUMERO_DOUTEUX = 0.4
SEUIL_MEME_NUMERO_SUR = 0.6
SEUIL_LIBELLE_IDENTIQUE = 0.85
# Postes renommés depuis 2025 (ancien intitulé -> intitulé actuel), appliqués avant comparaison.
SYNONYMES = [
    ("coordinateur technique", "superviseur technique"),
    ("coordinateur socio orga", "responsable operationnel"),
    ("directeur regional", "directeur"),
    ("assistant admin", "admin"),
    ("agent admin", "admin"),
]
# Mots de nature (salaire, IRSA...) : une ressemblance qui ne tient qu'à eux ne suffit pas
# pour proposer un compte d'une autre sous-famille (ex. IRSA Animateur -> IRSA Directeur).
_MOTS_GENERIQUES = {
    "salaire", "irsa", "charges", "cnaps", "fmfp", "indemnite", "frais", "materiaux", "main", "oeuvre",
    "fournitures", "paiement", "achat", "achats", "credit", "entretien", "carburant", "primes", "assurance",
}


def normaliser(texte: str) -> str:
    texte = unicodedata.normalize("NFKD", str(texte or "").casefold())
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = re.sub(r"^\d+(\.\d+)*\.?\s*", "", texte)  # numérotation de budget « 2.1.5. »
    mots = [m for m in re.split(r"[^a-z0-9]+", texte) if m and m not in _MOTS_NEUTRES]
    texte = " ".join(mots)
    for ancien, nouveau in SYNONYMES:
        texte = re.sub(rf"\b{ancien}\b", nouveau, texte)
    return texte


def _mots_specifiques(texte: str) -> set:
    return {m for m in normaliser(texte).split() if m not in _MOTS_GENERIQUES and len(m) > 2}


def similarite(a: str, b: str) -> float:
    na, nb = normaliser(a), normaliser(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def comptes_actuels() -> list[dict]:
    """Comptes actuels de Soakoja (un par numéro), triés par numéro."""
    from apps.accounting.services.analyse_couts_ouvrages import _soakoja_org_ids

    vus = {}
    for code, nom in Compte.objects.filter(organisation_id__in=_soakoja_org_ids()).exclude(
        compte__isnull=True
    ).values_list("compte", "nom_compte"):
        code = (code or "").strip()
        if code and code not in vus:
            vus[code] = nom or ""
    return [{"code": code, "nom": vus[code]} for code in sorted(vus)]


def proposer(ancien_code: str, ancien_noms: list[str], actuels: list[dict]) -> dict | None:
    """Proposition pour un ancien compte : {code, nom, raison, score, a_verifier}."""
    par_code = {c["code"]: c for c in actuels}

    def note(cible):
        return max((similarite(n, cible["nom"]) for n in ancien_noms), default=0.0)

    def resultat(cible, score, raison, a_verifier):
        return {"code": cible["code"], "nom": cible["nom"], "score": round(score * 100),
                "raison": raison, "a_verifier": a_verifier}

    meme = par_code.get(ancien_code)
    score_meme = note(meme) if meme else 0.0
    if meme and score_meme >= SEUIL_MEME_NUMERO_SUR:
        return resultat(meme, score_meme, "Même numéro", False)

    specifiques = set().union(*(_mots_specifiques(n) for n in ancien_noms)) if ancien_noms else set()

    def partage_un_mot(cible):
        return not specifiques or bool(specifiques & _mots_specifiques(cible["nom"]))

    # Libellé quasi identique sous un autre numéro de la même classe (ex. 635201 et 635301 permutés).
    autres = [c for c in actuels if c["code"][:3] == ancien_code[:3] and c is not meme and partage_un_mot(c)]
    if autres:
        score, cible = max(((note(c), c) for c in autres), key=lambda x: x[0])
        if score >= SEUIL_LIBELLE_IDENTIQUE and score > score_meme:
            raison = "Libellé quasi identique" + (f" (le numéro {ancien_code} désigne aujourd'hui « {meme['nom']} »)" if meme else "")
            return resultat(cible, score, raison, meme is not None)

    if meme:
        return resultat(meme, score_meme, "Même numéro", score_meme < SEUIL_MEME_NUMERO_DOUTEUX)

    for longueur in (4, 3):
        famille = [c for c in actuels if c["code"][:longueur] == ancien_code[:longueur]]
        if longueur == 3:
            # Famille large : il faut au moins un mot commun hors mots de nature.
            famille = [c for c in famille if partage_un_mot(c)]
        if not famille:
            continue
        score, cible = max(((note(c), c) for c in famille), key=lambda x: x[0])
        if len(famille) == 1 or score >= SEUIL_PROPOSITION:
            seul = " (seul compte)" if len(famille) == 1 else ""
            return resultat(cible, score, f"Même famille {ancien_code[:longueur]}{seul}", score < SEUIL_PROPOSITION)
    return None


def lister_anciens_comptes(classe: str = "", recherche: str = "", statut: str = "") -> dict:
    """Anciens comptes avec totaux, raccordement enregistré et proposition."""
    qs = EcritureHistorique.objects.all()
    if classe:
        qs = qs.filter(compte__startswith=classe)
    stats = {
        r["compte"]: r for r in qs.values("compte").annotate(
            n=Count("id"), debit=Sum("debit"), credit=Sum("credit"),
            premier=Min("exercice"), dernier=Max("exercice"),
        )
    }
    noms = {}
    for code, nom, n in qs.values_list("compte", "nom_compte").annotate(n=Count("id")).order_by("-n"):
        if nom and nom not in noms.setdefault(code, []):
            noms[code].append(nom)
    enregistres = {c.ancien_compte: c for c in CorrespondanceCompteHistorique.objects.filter(ancien_compte__in=stats)}
    actuels = comptes_actuels()
    noms_actuels = {c["code"]: c["nom"] for c in actuels}
    recherche_n = normaliser(recherche) if recherche else ""

    lignes = []
    compteurs = {"total": 0, "valide": 0, "ignore": 0, "propose": 0, "aucun": 0}
    for code in sorted(stats):
        s = stats[code]
        noms_code = noms.get(code, [])
        enr = enregistres.get(code)
        proposition = None if enr else proposer(code, noms_code, actuels)
        if enr and enr.ignore:
            etat = "ignore"
        elif enr and enr.compte_actuel:
            etat = "valide"
        elif proposition:
            etat = "propose"
        else:
            etat = "aucun"
        compteurs["total"] += 1
        compteurs[etat] += 1
        if statut and statut != etat:
            continue
        if recherche_n and recherche_n not in normaliser(" ".join(noms_code)) and recherche.strip() not in code:
            continue
        nature = (code[:1] == "7")
        montant = (s["credit"] or 0) - (s["debit"] or 0) if nature else (s["debit"] or 0) - (s["credit"] or 0)
        lignes.append({
            "ancien_compte": code,
            "noms": noms_code,
            "nb_lignes": s["n"],
            "montant": montant,
            "premier": s["premier"],
            "dernier": s["dernier"],
            "etat": etat,
            "compte_actuel": enr.compte_actuel if enr else "",
            "compte_actuel_nom": noms_actuels.get(enr.compte_actuel, "") if enr and enr.compte_actuel else "",
            "note": enr.note if enr else "",
            "modifie_par": enr.modifie_par if enr else "",
            "modifie_le": enr.modifie_le if enr else None,
            "proposition": proposition,
        })
    return {"lignes": lignes, "compteurs": compteurs, "comptes_actuels": actuels}


def enregistrer(ancien_compte: str, compte_actuel: str, ignore: bool, utilisateur: str, note: str = ""):
    """Crée/modifie un raccordement. compte_actuel vide et ignore=False = retour à « non raccordé »."""
    ancien_compte = (ancien_compte or "").strip()
    compte_actuel = (compte_actuel or "").strip()
    if not ancien_compte or not EcritureHistorique.objects.filter(compte=ancien_compte).exists():
        raise ValueError(f"Ancien compte inconnu : {ancien_compte}")
    if not ignore and not compte_actuel:
        CorrespondanceCompteHistorique.objects.filter(ancien_compte=ancien_compte).delete()
        return None
    if compte_actuel and compte_actuel not in {c["code"] for c in comptes_actuels()}:
        raise ValueError(f"Compte actuel inconnu : {compte_actuel}")
    obj, _ = CorrespondanceCompteHistorique.objects.update_or_create(
        ancien_compte=ancien_compte,
        defaults={"compte_actuel": "" if ignore else compte_actuel, "ignore": bool(ignore),
                  "modifie_par": utilisateur or "", "note": (note or "")[:255]},
    )
    return obj
