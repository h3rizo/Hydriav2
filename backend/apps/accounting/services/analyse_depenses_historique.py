"""Analyse des dépenses sur toute l'existence : compta avant 2025 + DiameX.

- Avant le 1er janvier 2025 : `EcritureHistorique` des anciens comptes raccordés
  (CorrespondanceCompteHistorique) aux comptes actuels choisis. Montant d'une
  dépense = débit - crédit (crédit - débit pour un compte 7).
- À partir du 1er janvier 2025 : `BaseDiameX` de Soakoja, montant = sortie -
  entrée (entrée - sortie pour un compte 7). Les 80 lignes DiameX de décembre
  2024 sont ignorées : décembre 2024 est déjà dans l'archive.
- Le plan actuel est la référence : un compte actuel regroupe ses anciens
  comptes raccordés. La page reçoit une série par compte actuel (classes 6 et 2)
  et coche ceux du regroupement choisi ; les cases à cocher font le reste.
- Préfixes d'une ligne de regroupement (ex. « ST,ARS ») : ne gardent que les
  lignes DiameX dont le libellé commence par ce préfixe de poste. Avant 2025 les
  libellés ne disent pas le poste : l'ancien compte raccordé est pris entier.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.db.models.functions import ExtractMonth, ExtractYear
from django.utils import timezone

from apps.accounting.models import BaseDiameX
from apps.accounting.models_historique import (
    CorrespondanceCompteHistorique,
    EcritureHistorique,
    RegroupementAnalyse,
)
from apps.accounting.services.analyse_couts_ouvrages import SOAKOJA_FICHIER_SOURCE_MARQUEUR
from apps.accounting.services.raccordement_comptes import comptes_actuels

D0 = Decimal("0")
DATE_BASCULE = date(2025, 1, 1)
_PREFIXE_RE = re.compile(r"^[\s_]*([A-Za-z]+)(?=[\s_])")
MOIS_COURTS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def prefixe_libelle(description: str) -> str:
    """Préfixe de poste d'un libellé DiameX (« _ST PEROLIN_... » -> « ST »)."""
    m = _PREFIXE_RE.match(description or "")
    return m.group(1).upper() if m else ""


def _liste_prefixes(texte: str) -> list[str]:
    return [p.strip().upper() for p in (texte or "").replace(";", ",").split(",") if p.strip()]


@dataclass
class LigneAnalyse:
    compte: str
    rubrique: str
    prefixes: list[str] = field(default_factory=list)


@dataclass
class ParamsAnalyse:
    lignes: list[LigneAnalyse]          # lignes du regroupement choisi (préfixes)
    annee_debut: int
    annee_fin: int
    granularite: str = "annee"          # "annee" ou "mois"
    regroupement: RegroupementAnalyse | None = None
    selection: list[str] = field(default_factory=list)  # comptes cochés au chargement

    @classmethod
    def from_request(cls, request) -> "ParamsAnalyse":
        get = request.GET
        aujourd_hui = timezone.localdate()

        def entier(nom, defaut):
            try:
                return int(get.get(nom) or defaut)
            except (TypeError, ValueError):
                return defaut

        annee_debut = entier("debut", 2019)
        annee_fin = entier("fin", aujourd_hui.year)
        if annee_fin < annee_debut:
            annee_debut, annee_fin = annee_fin, annee_debut
        granularite = "mois" if get.get("granularite") == "mois" else "annee"
        regroupement = None
        lignes = []
        rid = get.get("regroupement")
        if rid and rid.isdigit():
            regroupement = RegroupementAnalyse.objects.prefetch_related("lignes").filter(pk=int(rid)).first()
        if regroupement:
            lignes = [LigneAnalyse(l.compte_actuel, l.rubrique, l.liste_prefixes()) for l in regroupement.lignes.all()]
        codes = {c["code"] for c in comptes_actuels()}
        choisis = [c.strip() for c in get.getlist("compte") if c.strip() in codes]
        selection = list(dict.fromkeys(choisis)) if choisis else [l.compte for l in lignes]
        return cls(lignes=lignes, annee_debut=annee_debut, annee_fin=annee_fin,
                   granularite=granularite, regroupement=regroupement, selection=selection)


def _est_depense(code: str) -> bool:
    return (code or "")[:1] in ("6", "2")


def construire_donnees(params: ParamsAnalyse) -> dict:
    """Séries par compte actuel (classes 6 et 2) sur la période, pour le graphique à cases à cocher.

    Un compte actuel additionne ses anciens comptes raccordés (avant 2025) et ses
    lignes DiameX (depuis 2025). Les préfixes du regroupement choisi filtrent les
    lignes DiameX de leur compte.
    """
    noms = {c["code"]: c["nom"] for c in comptes_actuels()}
    codes = [code for code in noms if _est_depense(code)]
    prefixes = {l.compte: l.prefixes for l in params.lignes if l.prefixes}
    rubriques = {l.compte: l.rubrique for l in params.lignes if l.rubrique}
    aujourd_hui = timezone.localdate()
    debut = date(params.annee_debut, 1, 1)
    fin = min(date(params.annee_fin, 12, 31), aujourd_hui)
    par_mois = params.granularite == "mois"

    # Périodes (années ou mois) jusqu'à aujourd'hui.
    premiere_date = EcritureHistorique.objects.order_by("date_ecriture").values_list("date_ecriture", flat=True).first()
    periodes = []
    for annee in range(params.annee_debut, params.annee_fin + 1):
        if par_mois:
            for mois in range(1, 13):
                if date(annee, mois, 1) <= aujourd_hui:
                    periodes.append({"cle": f"{annee}-{mois:02d}", "libelle": f"{MOIS_COURTS[mois - 1]} {annee}",
                                     "annee": annee, "mois": mois, "nb_mois": 1})
        elif date(annee, 1, 1) <= aujourd_hui:
            mois_debut = premiere_date.month if premiere_date and premiere_date.year == annee else 1
            mois_fin = aujourd_hui.month if annee == aujourd_hui.year else 12
            periodes.append({"cle": str(annee), "libelle": str(annee), "annee": annee, "mois": 0,
                             "nb_mois": max(1, mois_fin - mois_debut + 1)})
    for p in periodes:
        p["source"] = "Avant 2025" if p["annee"] < DATE_BASCULE.year else "DiameX"
    index = {(p["annee"], p["mois"]): i for i, p in enumerate(periodes)}
    valeurs = defaultdict(lambda: [D0] * len(periodes))

    def ajouter(code, annee, mois, montant):
        i = index.get((annee, mois if par_mois else 0))
        if i is not None:
            valeurs[code][i] += montant

    # --- Avant 2025 : anciens comptes raccordés, fondus dans leur compte actuel ---
    anciens_par_actuel = defaultdict(list)
    for ancien, actuel in CorrespondanceCompteHistorique.objects.filter(
        ignore=False, compte_actuel__in=codes,
    ).values_list("ancien_compte", "compte_actuel"):
        anciens_par_actuel[actuel].append(ancien)
    actuel_de = {a: actuel for actuel, liste in anciens_par_actuel.items() for a in liste}
    if actuel_de and debut < DATE_BASCULE:
        for r in EcritureHistorique.objects.filter(
            compte__in=list(actuel_de), date_ecriture__gte=debut, date_ecriture__lt=DATE_BASCULE,
        ).annotate(a=ExtractYear("date_ecriture"), m=ExtractMonth("date_ecriture")).values(
            "compte", "a", "m",
        ).annotate(d=Sum("debit"), c=Sum("credit")):
            ajouter(actuel_de[r["compte"]], r["a"], r["m"], (r["d"] or D0) - (r["c"] or D0))

    # --- À partir de 2025 : DiameX Soakoja ---------------------------------------
    if fin >= DATE_BASCULE:
        base_qs = BaseDiameX.objects.filter(
            fichier_source__icontains=SOAKOJA_FICHIER_SOURCE_MARQUEUR,
            date_m__gte=max(debut, DATE_BASCULE), date_m__lte=fin,
        )
        sans_filtre = [c for c in codes if c not in prefixes]
        for r in base_qs.filter(compte_code__in=sans_filtre).annotate(
            a=ExtractYear("date_m"), m=ExtractMonth("date_m"),
        ).values("compte_code", "a", "m").annotate(i=Sum("montant_in"), o=Sum("montant_out")):
            ajouter(r["compte_code"], r["a"], r["m"], Decimal(str(r["o"] or 0)) - Decimal(str(r["i"] or 0)))
        for code, garder in prefixes.items():
            if code not in noms:
                continue
            garder = set(garder)
            for r in base_qs.filter(compte_code=code).values(
                "date_m", "description", "montant_in", "montant_out",
            ).iterator(chunk_size=2000):
                if prefixe_libelle(r["description"]) in garder:
                    ajouter(code, r["date_m"].year, r["date_m"].month,
                            Decimal(str(r["montant_out"] or 0)) - Decimal(str(r["montant_in"] or 0)))

    selection = [c for c in params.selection if c in noms]
    comptes = []
    for code in sorted(codes):
        serie = valeurs.get(code)
        total = sum(serie, D0) if serie else D0
        if not total and code not in selection:
            continue
        comptes.append({
            "code": code,
            "nom": noms[code],
            "rubrique": rubriques.get(code, ""),
            "prefixes": ", ".join(prefixes.get(code, [])),
            "anciens": sorted(anciens_par_actuel.get(code, [])),
            "valeurs": [int(round(v)) for v in (serie or [D0] * len(periodes))],
            "total": int(round(total)),
        })
    return {
        "periodes": periodes,
        "comptes": comptes,
        "selection": selection,
        "date_bascule": DATE_BASCULE.isoformat(),
        "par_mois": par_mois,
    }


def regroupements() -> list[dict]:
    return [
        {
            "id": r.id, "nom": r.nom, "description": r.description,
            "lignes": [
                {"compte": l.compte_actuel, "rubrique": l.rubrique, "prefixes": l.prefixes}
                for l in r.lignes.all()
            ],
        }
        for r in RegroupementAnalyse.objects.prefetch_related("lignes")
    ]


def enregistrer_regroupement(data: dict, utilisateur: str) -> RegroupementAnalyse:
    """Crée ou remplace un regroupement à partir du JSON de la page."""
    from django.db import transaction

    nom = (data.get("nom") or "").strip()
    if not nom:
        raise ValueError("Nom obligatoire")
    codes = {c["code"] for c in comptes_actuels()}
    lignes = []
    for i, l in enumerate(data.get("lignes") or []):
        code = (l.get("compte") or "").strip()
        if not code:
            continue
        if code not in codes:
            raise ValueError(f"Compte actuel inconnu : {code}")
        if code in {x[0] for x in lignes}:
            raise ValueError(f"Compte en double : {code}")
        lignes.append((code, (l.get("rubrique") or "").strip()[:100], ",".join(_liste_prefixes(l.get("prefixes")))[:200], i))
    if not lignes:
        raise ValueError("Ajoutez au moins un compte")
    with transaction.atomic():
        rid = data.get("id")
        regroupement = RegroupementAnalyse.objects.filter(pk=rid).first() if rid else None
        if RegroupementAnalyse.objects.filter(nom=nom).exclude(pk=getattr(regroupement, "pk", None)).exists():
            raise ValueError("Un regroupement porte déjà ce nom")
        if regroupement is None:
            regroupement = RegroupementAnalyse(cree_par=utilisateur or "")
        regroupement.nom = nom
        regroupement.description = (data.get("description") or "").strip()[:500]
        regroupement.save()
        regroupement.lignes.all().delete()
        for code, rubrique, prefixes, ordre in lignes:
            regroupement.lignes.create(compte_actuel=code, rubrique=rubrique, prefixes=prefixes, ordre=ordre)
    return regroupement
