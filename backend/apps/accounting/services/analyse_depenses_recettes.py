"""
Analyse des dépenses (par niveau de dépenses) et des recettes (par compte et
Activ) de Soakoja, à partir des écritures DiameX.

- Dépenses : comptes de classes 6 et 2, montant = sortie - entrée, classées par
  le niveau de dépenses du compte (Compte.niveau_depense, vide = « Non classé »).
- Recettes : comptes de classe 7, montant = entrée - sortie.
- Activ d'une ligne : colonne Activ (EHAFNVSKJ, EHAVAVSKJ, EHATANSKJ,
  EHATRANSKJ en 2026), sinon déduit de la colonne Prog (nom de la base), sinon
  « Sans activ ». Le filtre propose les Activ présents dans les écritures de
  l'année. Un Activ rattaché à une base (Base.volet) limite le périmètre aux
  ouvrages de cette base ; un Activ transversal (sans base, ex. EHATRANSKJ)
  garde tous les points d'eau.
- Filtre géographique : une ligne dont le libellé désigne un ouvrage compte
  entièrement dans la zone de cet ouvrage (0 hors zone) ; les autres lignes
  (salaires, siège, véhicules...) sont réparties au prorata des points d'eau
  publics maintenus de la zone dans le périmètre (Activ compris).
- Point d'eau public maintenu : point branché, non arrêté, hors privés et BP,
  d'un ouvrage géré aujourd'hui par Soakoja (même règle que l'analyse des coûts
  par ouvrage).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import F as models_f, Q
from django.utils import timezone

from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
from apps.accounting.models import BaseDiameX
from apps.accounting.services.analyse_couts_ouvrages import (
    SOAKOJA_FICHIER_SOURCE_MARQUEUR,
    _normaliser_texte,
    _soakoja_org_ids,
    options_geo_soakoja,
)
from apps.billing.models import ModaliteGestion, PointEau
from apps.organization.models import Base, Compte

D0 = Decimal("0")
MOIS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]
NIVEAUX = list(Compte.NIVEAU_DEPENSE_CHOICES) + [(None, "Non classé")]
COMPTES_RECETTES_OUVRAGE = ("707401", "748411", "748415")
TAUX_EUR_DEFAUT = Decimal("5000")
# Recettes non comptées par défaut (décochables / recochables sur la page).
RECETTES_EXCLUES_DEFAUT = frozenset({"748220", "761002", "761000", "761001"})
# Ordre de couverture des dépenses par les recettes.
# Les comptes sans niveau (« Non classé ») restent hors analyse : montant
# affiché à part pour le rapprochement avec la comptabilité.
ORDRE_COUVERTURE = (1, 2, 3)
SANS_VOLET = ""


def _int(value, defaut):
    try:
        return int(value)
    except (TypeError, ValueError):
        return defaut


def _sauf_zero(valeur):
    """None (cellule vide) pour un montant qui s'afficherait 0."""
    return None if abs(valeur) < 0.5 else valeur


def _pourcentage(numerateur, denominateur):
    """Pourcentage entier (0,5 vers le haut), None si le dénominateur est nul."""
    if not denominateur:
        return None
    return int((Decimal(numerateur) * 100 / Decimal(denominateur)) + Decimal("0.5"))


@dataclass
class ParamsAnalyseDepenses:
    annee: int
    mois_debut: int
    mois_fin: int
    volet: str = ""
    region_id: str = ""
    district_id: str = ""
    commune_id: str = ""
    devise: str = "MGA"
    taux: Decimal = TAUX_EUR_DEFAUT
    recettes_exclues: frozenset = field(default_factory=lambda: RECETTES_EXCLUES_DEFAUT)
    # Période libre (export Excel) : remplace annee / mois_debut / mois_fin.
    du: date | None = None
    au: date | None = None

    @classmethod
    def from_request(cls, request) -> "ParamsAnalyseDepenses":
        get = request.GET.get
        today = timezone.localdate()
        annee = _int(get("annee"), today.year)
        fin_defaut = today.month if annee == today.year else 12
        debut = min(max(_int(get("mois_debut"), 1), 1), 12)
        fin = min(max(_int(get("mois_fin"), fin_defaut), 1), 12)
        if debut > fin:
            debut, fin = fin, debut
        try:
            taux = Decimal(str(get("taux") or TAUX_EUR_DEFAUT).replace(" ", "").replace(",", "."))
        except InvalidOperation:
            taux = TAUX_EUR_DEFAUT
        if taux <= 0:
            taux = TAUX_EUR_DEFAUT
        devise = "EUR" if (get("devise") or "").upper() == "EUR" else "MGA"
        brut = get("exclure")
        if brut is None:
            exclues = RECETTES_EXCLUES_DEFAUT
        else:
            exclues = frozenset(code.strip() for code in brut.split(",") if code.strip())
        return cls(
            annee=annee,
            mois_debut=debut,
            mois_fin=fin,
            volet=(get("activ") or get("volet") or "").strip().upper(),
            region_id=(get("region") or "").strip(),
            district_id=(get("district") or "").strip(),
            commune_id=(get("commune") or "").strip(),
            devise=devise,
            taux=taux,
            recettes_exclues=exclues,
        )

    @property
    def date_debut(self) -> date:
        if self.du:
            return self.du
        return date(self.annee, self.mois_debut, 1)

    @property
    def date_fin(self) -> date:
        if self.au:
            return self.au
        suivant = date(self.annee + 1, 1, 1) if self.mois_fin == 12 else date(self.annee, self.mois_fin + 1, 1)
        return date.fromordinal(suivant.toordinal() - 1)

    @property
    def nb_mois(self) -> int:
        return self.mois_fin - self.mois_debut + 1

    @property
    def filtre_geo(self) -> bool:
        return bool(self.region_id or self.district_id or self.commune_id)

    @property
    def diviseur(self) -> Decimal:
        return self.taux if self.devise == "EUR" else Decimal("1")


# --------------------------------------------------------------------------- #
# Volets                                                                      #
# --------------------------------------------------------------------------- #
def _bases_soakoja():
    return list(
        Base.objects.filter(organisation_id__in=_soakoja_org_ids())
        .exclude(volet__isnull=True).exclude(volet="")
        .values("nom_base", "volet")
    )


def _cles_prog(bases):
    """(mot-clé normalisé du nom de base, volet) pour déduire le volet de la colonne Prog."""
    cles = []
    for base in bases:
        mot = _normaliser_texte(base["nom_base"]).split()
        if mot:
            cles.append((mot[0], base["volet"].strip().upper()))
    return cles


def volet_de_ligne(activ, prog, cles_prog) -> str:
    activ = (activ or "").strip().upper()
    if activ:
        return activ
    texte = _normaliser_texte(prog)
    for mot, volet in cles_prog:
        if mot and mot in texte:
            return volet
    return SANS_VOLET


def lieux_activ(bases) -> dict:
    """Activ -> nom de la base (lieu) ; absent pour un Activ transversal."""
    return {base["volet"].strip().upper(): base["nom_base"] for base in bases}


def libelles_volets(bases) -> dict:
    """Activ -> « CODE (lieu) » ; un code sans base s'affiche seul."""
    libelles = {code: f"{code} ({lieu})" for code, lieu in lieux_activ(bases).items()}
    libelles[SANS_VOLET] = "Sans activ"
    return libelles


def activs_disponibles(annee, bases) -> list:
    """Activ présents dans les écritures Soakoja de l'année (+ ceux des bases)."""
    lieux = lieux_activ(bases)
    codes = {
        (code or "").strip().upper()
        for code in BaseDiameX.objects.filter(
            fichier_source__icontains=SOAKOJA_FICHIER_SOURCE_MARQUEUR, date_m__year=annee,
        ).exclude(activ__isnull=True).exclude(activ="").values_list("activ", flat=True).distinct()
    }
    codes.discard("")
    if not codes:
        codes = set(lieux)
    return [{"code": code, "lieu": lieux.get(code, "")} for code in sorted(codes)]


# --------------------------------------------------------------------------- #
# Périmètre ouvrages / points d'eau                                           #
# --------------------------------------------------------------------------- #
def charger_perimetre(params: ParamsAnalyseDepenses) -> dict:
    """
    Ouvrages et points d'eau publics maintenus : même périmètre que le tableau
    de bord principal (/dashboard/, organisation Soakoja, année de l'analyse).
    Ouvrages gérés par Soakoja sur l'année, hors suspendus / potentiels ; point
    actif = branché, ni coupé ni abandonné (historique CoupureEau) ; public =
    actif et type d'abonné autre que « Privé ». En zone filtrée, comme sur le
    tableau de bord, seuls les points situés dans la zone comptent.
    """
    from hydria.views import _build_dashboard_service_scope
    from apps.billing.points_eau_statut import filtrer_points_annee
    from apps.organization.models import Ouvrage
    from apps.organization.scoping import filter_ouvrages_by_gestionnaire_period

    soakoja_ids = [str(i) for i in _soakoja_org_ids()]
    # Activ transversal (sans base) : pas de restriction des ouvrages.
    volet_perimetre = params.volet if params.volet in lieux_activ(_bases_soakoja()) else ""

    # Volet d'un ouvrage : base de l'agent responsable de sa modalité active.
    volet_by_ouvrage = {}
    nom_by_ouvrage = {}
    for row in ModaliteGestion.objects.filter(
        gestionnaire_id__in=soakoja_ids, date_fin__isnull=True,
    ).values("ouvrage_id", "ouvrage__nom_ouvrage", "employe__base__volet"):
        oid = row["ouvrage_id"]
        nom_by_ouvrage.setdefault(oid, row["ouvrage__nom_ouvrage"] or "")
        volet = (row["employe__base__volet"] or "").strip().upper()
        if volet or oid not in volet_by_ouvrage:
            volet_by_ouvrage[oid] = volet

    ouvrages_qs = Ouvrage.objects.filter(pointeau__isnull=False).distinct()
    ouvrages_qs = filter_ouvrages_by_gestionnaire_period(
        ouvrages_qs, soakoja_ids, params.annee, limit_current_year_to_today=True,
    ) if soakoja_ids else ouvrages_qs.none()
    ouvrages_qs = ouvrages_qs.filter(
        Q(annee_realisation__lte=params.annee)
        | Q(annee_realisation__isnull=True, annee_realisation_avant__lte=params.annee)
    )
    points_qs = filtrer_points_annee(
        PointEau.objects.filter(ouvrage_id__in=ouvrages_qs.values_list("id", flat=True)), params.annee,
    )
    ouvrages_service, points_scope, points_actifs, coupes_ids, abandonnes_ids = _build_dashboard_service_scope(
        points_qs, ouvrages_qs, annee=params.annee,
    )
    for oid, nom in ouvrages_service.values_list("id", "nom_ouvrage"):
        nom_by_ouvrage.setdefault(oid, nom or "")
    actifs_ids = set(points_actifs.values_list("id", flat=True))

    def _dans_zone(row):
        if params.commune_id:
            return str(row["commune"] or "") == params.commune_id
        if params.district_id:
            return str(row["district"] or "") == params.district_id
        if params.region_id:
            return str(row["region"] or "") == params.region_id
        return True

    comptage_by_ouvrage = {}
    commune_nom_by_ouvrage = {}
    pe_volet = 0
    pe_zone = 0
    for row in points_scope.annotate(
        commune=models_f("parcelle__village__fokontany__commune_id"),
        commune_nom=models_f("parcelle__village__fokontany__commune__nom_commune"),
        district=models_f("parcelle__village__fokontany__commune__district_id"),
        region=models_f("parcelle__village__fokontany__commune__district__region_id"),
    ).values("id", "ouvrage_id", "typeabonne", "datebranchement", "commune", "commune_nom", "district", "region"):
        oid = row["ouvrage_id"]
        if volet_perimetre and volet_by_ouvrage.get(oid, "") != volet_perimetre:
            continue
        public = row["id"] in actifs_ids and (row["typeabonne"] or "") != "prive"
        if public:
            pe_volet += 1
        if not _dans_zone(row):
            continue
        if public:
            pe_zone += 1
        compte = comptage_by_ouvrage.setdefault(oid, {
            "total": 0, "non_branches": 0, "coupes": 0, "abandonnes": 0, "prives": 0, "publics": 0,
        })
        if row["commune_nom"]:
            commune_nom_by_ouvrage.setdefault(oid, row["commune_nom"])
        compte["total"] += 1
        if row["datebranchement"] is None:
            compte["non_branches"] += 1
        elif row["id"] in abandonnes_ids:
            compte["abandonnes"] += 1
        elif row["id"] in coupes_ids:
            compte["coupes"] += 1
        elif row["id"] in actifs_ids and (row["typeabonne"] or "") == "prive":
            compte["prives"] += 1
        elif public:
            compte["publics"] += 1

    ouvrages_zone = set(comptage_by_ouvrage)
    part_zone = Decimal("1") if not params.filtre_geo else (
        Decimal(pe_zone) / Decimal(pe_volet) if pe_volet else D0
    )

    comptage = [
        dict(
            comptage_by_ouvrage[oid],
            ouvrage=nom_by_ouvrage.get(oid, ""),
            commune=commune_nom_by_ouvrage.get(oid, ""),
            volet=volet_by_ouvrage.get(oid, ""),
        )
        for oid in ouvrages_zone
    ]
    comptage.sort(key=lambda r: (r["commune"].lower(), r["ouvrage"].lower()))
    totaux_comptage = {
        cle: sum(r[cle] for r in comptage)
        for cle in ("total", "non_branches", "coupes", "abandonnes", "prives", "publics")
    }

    index_noms = []
    for oid, nom in nom_by_ouvrage.items():
        nom_norm = _normaliser_texte(nom).strip()
        if len(nom_norm) >= 4:
            index_noms.append((oid, nom_norm))
    index_noms.sort(key=lambda item: len(item[1]), reverse=True)

    return {
        "comptage": comptage,
        "totaux_comptage": totaux_comptage,
        "nom_by_ouvrage": nom_by_ouvrage,
        "ouvrages_zone": ouvrages_zone,
        "pe_zone": pe_zone,
        "pe_volet": pe_volet,
        "part_zone": part_zone,
        "index_noms": index_noms,
        "nb_ouvrages_zone": len(ouvrages_zone),
    }


def _ouvrages_de_ligne(row, compte_info, perimetre):
    """Ouvrages désignés par le libellé d'une ligne (liste, vide si non localisée)."""
    description = row.get("description") or ""
    code = (row.get("compte_code") or "").strip()
    multiple = ";" in description
    if not multiple:
        # Scan of the ouvrage names first: pure Python, much cheaper than the
        # description extractor (several ms per call, thousands of lines).
        texte = _normaliser_texte(description)
        for oid, nom in perimetre["index_noms"]:
            if f" {nom} " in texte:
                return [oid]
    if code in COMPTES_RECETTES_OUVRAGE or (compte_info and compte_info["localisable"]):
        cache = perimetre.setdefault("cache_extraction", {})
        cle = (description, code)
        if cle not in cache:
            extraction = extraire_ouvrage_et_mois_generique(description, code)
            candidats = extraction if isinstance(extraction, list) else [extraction]
            cache[cle] = [e["ouvrage_obj"].id for e in candidats if e and e.get("ouvrage_obj")]
        return cache[cle]
    return []


def _poids_ligne(row, compte_info, perimetre, params):
    """(poids dans la zone, ouvrages désignés, ligne localisée ?)."""
    if not params.filtre_geo:
        return Decimal("1"), "", False
    cibles = _ouvrages_de_ligne(row, compte_info, perimetre)
    if cibles:
        dans_zone = [oid for oid in cibles if oid in perimetre["ouvrages_zone"]]
        noms = ", ".join(perimetre["nom_by_ouvrage"].get(oid, "?") for oid in cibles)
        return Decimal(len(dans_zone)) / Decimal(len(cibles)), noms, True
    return perimetre["part_zone"], "", False


# --------------------------------------------------------------------------- #
# Lignes DiameX                                                               #
# --------------------------------------------------------------------------- #
def _comptes_soakoja():
    infos_par_code = {}
    infos_par_id = {}
    for compte in Compte.objects.filter(organisation_id__in=_soakoja_org_ids()).values(
        "id", "compte", "nom_compte", "niveau_depense", "necessite_ouvrage", "compte_ouvrage_analyse",
        "nature_declaration__nom", "nature_declaration__ordre",
    ):
        info = {
            "code": (compte["compte"] or "").strip(),
            "nom": compte["nom_compte"],
            "niveau": compte["niveau_depense"],
            "nature_decl": compte["nature_declaration__nom"],
            "nature_ordre": compte["nature_declaration__ordre"],
            "localisable": bool(compte["necessite_ouvrage"] or compte["compte_ouvrage_analyse"]),
        }
        infos_par_id[compte["id"]] = info
        if info["code"]:
            infos_par_code.setdefault(info["code"], info)
    return infos_par_code, infos_par_id


def _nature(code):
    premier = (code or "").strip()[:1]
    if premier in ("6", "2"):
        return "depense"
    if premier == "7":
        return "recette"
    return None


def lignes_diamex(params: ParamsAnalyseDepenses, cles_prog, compte_code=None):
    """Lignes Soakoja de la période et du volet, avec nature et compte."""
    qs = BaseDiameX.objects.filter(
        fichier_source__icontains=SOAKOJA_FICHIER_SOURCE_MARQUEUR,
        date_m__gte=params.date_debut,
        date_m__lte=params.date_fin,
    )
    if compte_code:
        qs = qs.filter(compte_code=compte_code)
    for row in qs.values(
        "id", "date_m", "rec", "description", "compte_code", "compte_id",
        "montant_in", "montant_out", "activ", "prog",
    ).iterator(chunk_size=2000):
        nature = _nature(row["compte_code"])
        if not nature:
            continue
        volet = volet_de_ligne(row["activ"], row["prog"], cles_prog)
        if params.volet and volet != params.volet:
            continue
        entree = Decimal(str(row["montant_in"] or 0))
        sortie = Decimal(str(row["montant_out"] or 0))
        row["nature"] = nature
        row["volet"] = volet
        row["montant"] = (sortie - entree) if nature == "depense" else (entree - sortie)
        yield row


# --------------------------------------------------------------------------- #
# Analyse                                                                     #
# --------------------------------------------------------------------------- #
def construire_analyse(params: ParamsAnalyseDepenses) -> dict:
    bases = _bases_soakoja()
    cles_prog = _cles_prog(bases)
    libelles = libelles_volets(bases)
    perimetre = charger_perimetre(params)
    infos_par_code, infos_par_id = _comptes_soakoja()

    depenses = {}   # code -> {...}
    recettes = {}   # code -> {...}
    volets_recettes = set()
    for row in lignes_diamex(params, cles_prog):
        code = (row["compte_code"] or "").strip()
        info = infos_par_id.get(row["compte_id"]) or infos_par_code.get(code)
        poids, _noms, localise = _poids_ligne(row, info, perimetre, params)
        montant = row["montant"] * poids
        cible = depenses if row["nature"] == "depense" else recettes
        entree = cible.setdefault(code, {
            "code": code,
            "nom": (info or {}).get("nom") or "(compte inconnu)",
            "niveau": (info or {}).get("niveau"),
            "nature_decl": (info or {}).get("nature_decl"),
            "nature_ordre": (info or {}).get("nature_ordre"),
            "montant": D0,
            "localise": D0,
            "quote_part": D0,
            "nb_lignes": 0,
            "par_volet": defaultdict(lambda: D0),
        })
        entree["montant"] += montant
        if params.filtre_geo:
            if localise:
                entree["localise"] += montant
            else:
                entree["quote_part"] += montant
        entree["nb_lignes"] += 1
        entree["par_volet"][row["volet"]] += montant
        if row["nature"] == "recette":
            volets_recettes.add(row["volet"])

    div = params.diviseur

    def m(valeur):
        return float(valeur / div)

    total_non_classe = sum((c["montant"] for c in depenses.values() if c["niveau"] is None), D0)
    total_depenses = sum((c["montant"] for c in depenses.values() if c["niveau"] is not None), D0)
    total_recettes = sum(
        (c["montant"] for c in recettes.values() if c["code"] not in params.recettes_exclues), D0
    )
    total_recettes_exclues = sum(
        (c["montant"] for c in recettes.values() if c["code"] in params.recettes_exclues), D0
    )
    pe = perimetre["pe_zone"]

    def _bloc_niveau(niveau, libelle):
        comptes = sorted(
            (c for c in depenses.values() if c["niveau"] == niveau),
            key=lambda c: c["montant"], reverse=True,
        )
        total = sum((c["montant"] for c in comptes), D0)
        return {
            "niveau": niveau,
            "cle": "nc" if niveau is None else str(niveau),
            "libelle": libelle,
            "montant": m(total),
            "part": _pourcentage(total, total_depenses) or 0,
            "cout_par_pe": m(total / pe) if pe else None,
            "nb_comptes": len(comptes),
            "comptes": [
                {
                    "code": c["code"],
                    "nom": c["nom"],
                    "montant": m(c["montant"]),
                    "localise": m(c["localise"]),
                    "quote_part": m(c["quote_part"]),
                    "nb_lignes": c["nb_lignes"],
                    "part": _pourcentage(c["montant"], total) or 0,
                }
                for c in comptes
            ],
        }

    niveaux = [_bloc_niveau(niveau, libelle) for niveau, libelle in NIVEAUX if niveau is not None]
    non_classe = _bloc_niveau(None, "Non classé")
    non_classe["part"] = None
    non_classe["cout_par_pe"] = None

    natures, natures_par_niveau = _analyse_natures(depenses, m, total_depenses + total_non_classe)

    # Couverture en cascade : les recettes couvrent d'abord le niveau 1 (au plus
    # 100 %), le solde passe ensuite aux niveaux 2 et 3.
    couverture = []
    solde = total_recettes
    libelles_niveaux = dict(NIVEAUX)
    for niveau in ORDRE_COUVERTURE:
        dep = sum((c["montant"] for c in depenses.values() if c["niveau"] == niveau), D0)
        if niveau is None and not dep:
            continue
        couvert = min(max(solde, D0), dep) if dep > 0 else D0
        solde -= couvert
        couverture.append({
            "libelle": libelles_niveaux[niveau],
            "depenses": m(dep),
            "couvert": m(couvert),
            "non_couvert": m(dep - couvert) if dep > 0 else 0.0,
            "taux": _pourcentage(couvert, dep) if dep > 0 else None,
        })
    solde_apres_couverture = m(solde) if solde > 0 else 0.0

    ordre_volets = sorted(volets_recettes, key=lambda v: (v == SANS_VOLET, v))
    lieux = lieux_activ(bases)
    colonnes_volets = [
        {"code": v, "libelle": v or libelles[SANS_VOLET], "lieu": lieux.get(v, "")} for v in ordre_volets
    ]
    lignes_recettes = []
    for c in sorted(recettes.values(), key=lambda c: c["montant"], reverse=True):
        lignes_recettes.append({
            "exclue": c["code"] in params.recettes_exclues,
            "code": c["code"],
            "nom": c["nom"],
            "montant": m(c["montant"]),
            "localise": m(c["localise"]),
            "quote_part": m(c["quote_part"]),
            "nb_lignes": c["nb_lignes"],
            "volets": [_sauf_zero(m(c["par_volet"].get(v, D0))) for v in ordre_volets],
        })
    totaux_volets = [
        _sauf_zero(m(sum(
            (c["par_volet"].get(v, D0) for c in recettes.values() if c["code"] not in params.recettes_exclues), D0
        )))
        for v in ordre_volets
    ]

    cout_pe = (total_depenses / pe) if pe else None
    return {
        "niveaux": niveaux,
        "natures": natures,
        "natures_par_niveau": natures_par_niveau,
        "couverture": couverture,
        "recettes": lignes_recettes,
        "colonnes_volets": colonnes_volets,
        "totaux_volets": totaux_volets,
        "total_depenses": m(total_depenses),
        "non_classe": non_classe,
        "total_depenses_comptables": m(total_depenses + total_non_classe),
        "total_recettes": m(total_recettes),
        "total_recettes_exclues": m(total_recettes_exclues),
        "solde_apres_couverture": solde_apres_couverture,
        "solde": m(total_recettes - total_depenses),
        "taux_couverture": _pourcentage(total_recettes, total_depenses),
        "pe_publics": pe,
        "nb_ouvrages": perimetre["nb_ouvrages_zone"],
        "part_zone": _pourcentage(perimetre["part_zone"], 1) if params.filtre_geo else None,
        "cout_par_pe": m(cout_pe) if cout_pe is not None else None,
        "cout_par_pe_annuel": m(cout_pe * 12 / params.nb_mois) if cout_pe is not None else None,
        "libelles_volets": libelles,
        "activ_transversal": bool(params.volet) and params.volet not in lieux,
        "comptage_pe": [
            dict(r, volet=libelles.get(r["volet"], r["volet"] or libelles[SANS_VOLET])) for r in perimetre["comptage"]
        ],
        "totaux_comptage_pe": perimetre["totaux_comptage"],
    }


def _cle_nature(compte):
    """(ordre, nom) de tri d'une nature ; les comptes sans nature passent en dernier."""
    nom = compte["nature_decl"]
    if not nom:
        return (1, 0, "")
    return (0, compte["nature_ordre"] or 0, nom.lower())


def _analyse_natures(depenses, m, total_comptable):
    """
    Dépenses par nature de déclaration (toutes les dépenses, niveau ou non) et
    natures regroupées par niveau de dépenses.

    - natures : une ligne par nature, montants ventilés par niveau (colonnes
      Niveau 1..3 + Non classé), part dans le total des dépenses en comptabilité.
    - natures_par_niveau : pour chaque niveau (Non classé en dernier), les
      natures qui le composent, avec leur part du niveau et leurs comptes.
    """
    cles_niveaux = [niveau for niveau, _ in NIVEAUX]

    def _comptes(comptes, total):
        return [
            {
                "code": c["code"],
                "nom": c["nom"],
                "montant": m(c["montant"]),
                "localise": m(c["localise"]),
                "quote_part": m(c["quote_part"]),
                "nb_lignes": c["nb_lignes"],
                "niveau": dict(NIVEAUX).get(c["niveau"]),
                "part": _pourcentage(c["montant"], total) or 0,
            }
            for c in sorted(comptes, key=lambda c: c["montant"], reverse=True)
        ]

    groupes = defaultdict(list)  # (tri, nom) -> comptes
    for c in depenses.values():
        groupes[(_cle_nature(c), c["nature_decl"] or "")].append(c)

    natures = []
    for i, ((_tri, nom), comptes) in enumerate(sorted(groupes.items(), key=lambda kv: kv[0][0])):
        total = sum((c["montant"] for c in comptes), D0)
        par_niveau = {n: sum((c["montant"] for c in comptes if c["niveau"] == n), D0) for n in cles_niveaux}
        natures.append({
            "cle": f"nat{i}",
            "nom": nom or "Sans nature de déclaration",
            "sans_nature": not nom,
            "montant": m(total),
            "part": _pourcentage(total, total_comptable) or 0,
            "niveaux": [_sauf_zero(m(par_niveau[n])) for n in cles_niveaux],
            "nb_comptes": len(comptes),
            "comptes": _comptes(comptes, total),
        })
    # Les natures les plus lourdes d'abord ; « Sans nature » reste en dernier.
    natures.sort(key=lambda n: (n["sans_nature"], -n["montant"]))

    natures_par_niveau = []
    for niveau, libelle in NIVEAUX:
        comptes_niveau = [c for c in depenses.values() if c["niveau"] == niveau]
        total_niveau = sum((c["montant"] for c in comptes_niveau), D0)
        if niveau is None and not comptes_niveau:
            continue
        cle_niveau = "nc" if niveau is None else str(niveau)
        sous = defaultdict(list)
        for c in comptes_niveau:
            sous[c["nature_decl"] or ""].append(c)
        lignes = []
        for nom, comptes in sous.items():
            total = sum((c["montant"] for c in comptes), D0)
            lignes.append({
                "nom": nom or "Sans nature de déclaration",
                "sans_nature": not nom,
                "montant": m(total),
                "part": _pourcentage(total, total_niveau) or 0,
                "nb_comptes": len(comptes),
                "comptes": _comptes(comptes, total),
            })
        lignes.sort(key=lambda n: (n["sans_nature"], -n["montant"]))
        for j, ligne in enumerate(lignes):
            ligne["cle"] = f"nn{cle_niveau}-{j}"
        natures_par_niveau.append({
            "niveau": niveau,
            "libelle": libelle,
            "hors_analyse": niveau is None,
            "montant": m(total_niveau),
            "natures": lignes,
        })
    return natures, natures_par_niveau


def detail_compte(params: ParamsAnalyseDepenses, compte_code: str, limite: int = 500) -> dict:
    """Lignes DiameX d'un compte (montants dans la zone), triées par montant décroissant."""
    bases = _bases_soakoja()
    cles_prog = _cles_prog(bases)
    libelles = libelles_volets(bases)
    perimetre = charger_perimetre(params) if params.filtre_geo else None
    infos_par_code, infos_par_id = _comptes_soakoja()
    lignes = []
    for row in lignes_diamex(params, cles_prog, compte_code=compte_code):
        info = infos_par_id.get(row["compte_id"]) or infos_par_code.get(compte_code)
        if perimetre:
            poids, localisation, _localise = _poids_ligne(row, info, perimetre, params)
        else:
            poids, localisation = Decimal("1"), ""
        if poids == 0:
            continue
        lignes.append({
            "date": row["date_m"].strftime("%d/%m/%Y") if row["date_m"] else "",
            "description": row["description"] or "",
            "volet": libelles.get(row["volet"], row["volet"]),
            "montant_ligne": float(row["montant"] / params.diviseur),
            "montant": float(row["montant"] * poids / params.diviseur),
            "poids": _pourcentage(poids, 1),
            "localisation": localisation or ("quote-part de zone" if perimetre else ""),
        })
    lignes.sort(key=lambda item: abs(item["montant"]), reverse=True)
    info = infos_par_code.get(compte_code) or {}
    return {
        "success": True,
        "compte": compte_code,
        "nom": info.get("nom") or "",
        "nb_lignes": len(lignes),
        "total": sum(item["montant"] for item in lignes),
        "lignes": lignes[:limite],
        "tronque": len(lignes) > limite,
        "devise": params.devise,
    }


def options_filtres(annee=None) -> dict:
    bases = _bases_soakoja()
    annee = annee or timezone.localdate().year
    return {
        "geo": options_geo_soakoja(),
        "volets": activs_disponibles(annee, bases),
        "mois": list(enumerate(MOIS_FR, start=1)),
    }


def lignes_export(params: ParamsAnalyseDepenses) -> dict:
    """Lignes DiameX de l'analyse, une par écriture, pour reconstituer l'analyse dans Excel.

    Mêmes règles que construire_analyse : montant = sortie - entrée (dépenses) ou
    entrée - sortie (recettes), Activ déduit de la colonne Prog à défaut, part
    de la zone si un filtre géographique est actif.
    """
    bases = _bases_soakoja()
    cles_prog = _cles_prog(bases)
    perimetre = charger_perimetre(params) if params.filtre_geo else None
    infos_par_code, infos_par_id = _comptes_soakoja()
    libelles_niveaux = dict(NIVEAUX)
    div = params.diviseur
    lignes = []
    for row in lignes_diamex(params, cles_prog):
        code = (row["compte_code"] or "").strip()
        info = infos_par_id.get(row["compte_id"]) or infos_par_code.get(code) or {}
        if perimetre:
            poids, localisation, _localise = _poids_ligne(row, info or None, perimetre, params)
        else:
            poids, localisation = Decimal("1"), ""
        depense = row["nature"] == "depense"
        lignes.append({
            "date": row["date_m"],
            "activ": row["volet"] or "Sans activ",
            "montant": row["montant"] * poids / div,
            "montant_ligne": row["montant"] / div,
            "poids": poids,
            "localisation": localisation,
            "niveau": libelles_niveaux.get(info.get("niveau")) if depense else "",
            "rec": row.get("rec"),
            "libelle": row["description"] or "",
            "compte": code,
            "nom_compte": info.get("nom") or "(compte inconnu)",
            "nature": "Dépense" if depense else "Recette",
            "nature_declaration": (info.get("nature_decl") or "") if depense else "",
            "recette_exclue": "" if depense else ("Oui" if code in params.recettes_exclues else "Non"),
        })
    lignes.sort(key=lambda l: (l["date"] or date.min, l["rec"] or 0, l["compte"]))
    return {"lignes": lignes, "libelles_volets": libelles_volets(bases)}
