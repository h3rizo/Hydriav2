"""Valeur Fin proposee dans la saisie comptable, d'apres la compta existante.

Etude de BaseDiameX (VPS, 2025-01 -> 2026-12, 11 905 lignes avec Fin) :
- Fin depend surtout du journal (CFAN / BFAN -> FAN) puis du compte ;
  compte + journal predit la valeur dans 98 % des cas, compte seul dans 95 % ;
- test sur 1 832 ecritures 2026-09 -> 2026-12 (historique anterieur seul) :
  98 % de propositions justes ;
- elle varie dans le temps (FAN jusqu'a 2026-04, RL Autres jusqu'a 2026-08
  sur Fenerive Est) : les ecritures recentes passent donc en premier.

Ordre d'essai : (compte + journal, 2 mois), (compte + base, 2 mois),
(compte + journal, 6 mois), (compte + base, 6 mois),
(compte + journal, tout), (compte + base, tout), (compte, 6 mois), (compte, tout).
Le premier niveau qui a au moins MIN_ECRITURES lignes donne la valeur la plus
frequente (Fin vide ignoree).
"""
from __future__ import annotations

import unicodedata
from datetime import timedelta

from django.db.models import Count
from django.utils import timezone

MIN_ECRITURES = 3
FENETRE_RECENTE_JOURS = 183
FENETRE_COURTE_JOURS = 61
DEBUT_HISTORIQUE = "2025-01-01"


def _norm(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def proposer_fin(compte_code, *, journal_code="", prog="", progs=None, valeurs_permises=(),
                 aujourd_hui=None):
    """-> {valeur, n, part, niveau} ou None."""
    from .models import BaseDiameX

    compte_code = (compte_code or "").strip()
    if not compte_code:
        return None
    permises = {_norm(v): v for v in valeurs_permises}
    aujourd_hui = aujourd_hui or timezone.localdate()
    recent = aujourd_hui - timedelta(days=FENETRE_RECENTE_JOURS)
    court = aujourd_hui - timedelta(days=FENETRE_COURTE_JOURS)

    base_qs = (BaseDiameX.objects.filter(compte_code=compte_code, date_m__gte=DEBUT_HISTORIQUE)
               .exclude(fin__isnull=True).exclude(fin=""))
    if progs:
        base_qs = base_qs.filter(prog__in=progs)

    niveaux = []
    if journal_code:
        cj = base_qs.filter(journal_code=journal_code)
        if prog:
            cj = cj.filter(prog=prog)
        niveaux.append(("compte + journal, 2 derniers mois", cj.filter(date_m__gte=court)))
    if prog:
        niveaux.append(("compte + base, 2 derniers mois", base_qs.filter(prog=prog, date_m__gte=court)))
    if journal_code:
        niveaux.append(("compte + journal, 6 derniers mois", cj.filter(date_m__gte=recent)))
    if prog:
        niveaux.append(("compte + base, 6 derniers mois", base_qs.filter(prog=prog, date_m__gte=recent)))
    if journal_code:
        niveaux.append(("compte + journal", cj))
    if prog:
        niveaux.append(("compte + base", base_qs.filter(prog=prog)))
    niveaux.append(("compte, 6 derniers mois", base_qs.filter(date_m__gte=recent)))
    niveaux.append(("compte", base_qs))

    for libelle, qs in niveaux:
        comptes = {}
        for row in qs.values("fin").annotate(n=Count("id")):
            cle = _norm(row["fin"])
            if permises and cle not in permises:
                continue
            comptes[cle] = comptes.get(cle, 0) + row["n"]
        total = sum(comptes.values())
        if total < MIN_ECRITURES:
            continue
        cle, n = max(comptes.items(), key=lambda kv: kv[1])
        return {
            "valeur": permises.get(cle, cle) if permises else cle,
            "n": n,
            "total": total,
            "part": int(n * 100 / total + 0.5),
            "niveau": libelle,
        }
    return None
