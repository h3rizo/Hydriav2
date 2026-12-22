"""Libelles et unites proposes par compte dans la saisie guidee.

Etude de la compta existante (BaseDiameX du VPS, ecritures 2024-12 -> 2026-12,
format `[NIF|ISI][ PREST]_[Fournisseur]_[Libelle]_[Unite]_[PU]_[reste]`) :

- certains comptes n'ont qu'un ou deux libelles possibles : la liste est
  **fermee** (606100 = Essence / L, 606107 = Gasoil ou Essence / L, credits
  telephone et internet...). L'operateur choisit, il ne tape pas ;
- les autres comptes gardent un libelle libre, mais avec des **suggestions** :
  les libelles recommandes ci-dessous puis ceux deja utilises sur le compte
  (par frequence, cf. `libelles_historiques`) ;
- l'unite est restreinte aux unites reellement employees sur le compte
  (« Fft » et non « Forfait », « Journee » et non « Jour »).

Ces listes completent la configuration des RegleSaisieCompte au moment de
l'affichage et de la composition (`appliquer_libelles_compte`) : rien n'est
ecrit en base, une modification ici vaut pour toutes les organisations.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter

# Unites relevees dans la compta (ordre = frequence globale).
UNITES_COURANTES = [
    "Fft", "U", "L", "Kg", "m", "m2", "m3", "Sac", "Paquet", "Boîte", "Bidon",
    "Rame", "Pièce", "Barre", "Voyage", "Mois", "Journée", "Nuité", "Pers",
]

# code compte (exact, ou prefixe termine par "*") -> regle de libelle
#   libelles : libelles recommandes (le 1er = le plus frequent)
#   libre    : False = liste fermee (choix impose), True = suggestions seulement
#   unites   : unites autorisees (None = UNITES_COURANTES)
COMPTE_LIBELLES = {
    # --- carburant : liste fermee -------------------------------------------
    "606100": {"libelles": ["Essence"], "libre": False, "unites": ["L"]},
    "606107": {"libelles": ["Gasoil", "Essence"], "libre": False, "unites": ["L"]},
    "606190": {"libelles": ["Essence"], "libre": False, "unites": ["L"]},
    # --- telecom : liste fermee ---------------------------------------------
    "626222": {"libelles": ["Crédit téléphone"], "libre": False, "unites": ["Fft", "U"]},
    "626320": {"libelles": ["Crédit internet"], "libre": False, "unites": ["Fft"]},
    "626321": {"libelles": ["Abonnement internet", "Crédit internet"], "libre": False,
               "unites": ["Mois", "Fft"]},
    # --- loyers, charges de bureau ------------------------------------------
    "613100": {"libelles": ["Loyer bureau", "Loyer magasin", "Loyer local",
                            "Loyer magasin de stockage"], "libre": False,
               "unites": ["Mois", "Fft", "Journée"]},
    "614142": {"libelles": ["Nettoyage bureau", "Electricité", "Eau", "Crédit électricité"],
               "libre": True, "unites": ["Fft", "Mois", "Journée"]},
    "622102": {"libelles": ["Hébergement VPS Hydria"], "libre": True, "unites": ["Fft"]},
    "616111": {"libelles": ["Assurance période du"], "libre": True, "unites": ["Fft"]},
    # --- vehicules ----------------------------------------------------------
    "615100": {"libelles": ["Lavage moto", "Entretien moto", "Mo réparation moto", "Mo vidange",
                            "Mo changement plaquette de frein", "Réparation pneu moto"],
               "libre": True, "unites": ["Fft", "U"]},
    "615102": {"libelles": ["Lavage voiture", "Mo réparation véhicule", "Réparation pneu"],
               "libre": True, "unites": ["Fft", "U"]},
    "602400": {"libelles": ["Plaquette de frein", "Huile moteur", "Ferodo", "Roulement",
                            "Chambre à air", "Câble embrayage"],
               "libre": True, "unites": ["U", "Fft", "L", "Bidon"]},
    "602402": {"libelles": [], "libre": True, "unites": ["U", "Fft"]},
    # --- prestations terrain ------------------------------------------------
    "621101": {"libelles": ["Prestation MI", "Nettoyage AH", "Décapage et nettoyage AH",
                            "Prestation agent hydraulique", "Frais de déplacement MI"],
               "libre": True, "unites": ["Fft", "Mois", "Journée"]},
    "621122": {"libelles": ["Prestation suivi chantier", "Mo suivi chantier"],
               "libre": True, "unites": ["Fft", "Mois", "U", "Pers", "m"]},
    "621508": {"libelles": ["Mo réparation fuite", "Mo creusement et rebouchage canal",
                            "Mo réparation panne", "Mo enterrement tuyau"],
               "libre": True, "unites": ["Fft", "Journée", "U", "Pers"]},
    "621511": {"libelles": ["Mo creusement canal", "Mo installation BP", "Mo installation kiosque"],
               "libre": True, "unites": ["Journée", "Fft", "Pers", "m"]},
    # --- deplacements, missions, reunions -----------------------------------
    "625202": {"libelles": ["Hébergement", "Nuité", "Frais de déplacement"],
               "libre": True, "unites": ["Nuité", "Fft"]},
    "608004": {"libelles": ["Repas", "Pause café", "Pause café et déjeuner"],
               "libre": True, "unites": ["U", "Fft"]},
    "623100": {"libelles": ["Diffusion spot publicitaire", "Annonce radio"],
               "libre": True, "unites": ["Mois", "U", "Fft"]},
    "626110": {"libelles": ["Envoi colis", "Frais d'envoi colis pièces compta",
                            "Frais d'envoi colis matériaux"],
               "libre": True, "unites": ["Fft", "U"]},
    # --- frais bancaires et de transfert ------------------------------------
    "627122": {"libelles": ["Agios", "Demande chéquier"], "libre": True, "unites": ["Fft"]},
    "627203": {"libelles": ["Frais tenue de compte", "Frais de gestion", "Frais de retrait"],
               "libre": True, "unites": ["Fft"]},
    "627204": {"libelles": ["Frais MVola", "Frais de retrait", "Frais de transfert"],
               "libre": True, "unites": ["Fft"]},
    "627304": {"libelles": ["Frais de transfert d'argent", "Frais d'envoi et de retrait MVola"],
               "libre": True, "unites": ["Fft"]},
    # --- fournitures --------------------------------------------------------
    "602206": {"libelles": ["Papier A4", "Rame A4", "Livre de caisse", "Cahier GM 100 pages"],
               "libre": True, "unites": ["U", "Fft", "Rame", "Paquet"]},
    "602221": {"libelles": ["Encaustique", "Cire", "Balai", "Pétrole"],
               "libre": True, "unites": ["U", "Boîte", "Fft", "L"]},
    "602254": {"libelles": [], "libre": True, "unites": ["U", "Fft", "Paquet", "Rame", "Boîte"]},
    "602274": {"libelles": ["Encre imprimante"], "libre": True, "unites": ["Fft", "U"]},
    "602301": {"libelles": [], "libre": True, "unites": ["U", "Fft"]},
    "605100": {"libelles": ["Sac à dos", "Botte", "Imperméable", "Cartable", "Casque moto",
                            "Gant pour moto"], "libre": True, "unites": ["U", "Fft"]},
    "618130": {"libelles": ["Impression", "Photocopie", "Reliure", "Plastification"],
               "libre": True, "unites": ["U", "Fft"]},
    # --- immobilisations ----------------------------------------------------
    "218*": {"libelles": [], "libre": True, "unites": ["Fft", "U", "Kg", "m"]},
}

_PREFIXE_FOURNISSEUR = re.compile(r"^(NIF|ISI)( PREST)?$", re.IGNORECASE)


def regle_libelle(compte_code: str):
    """Regle de libelle du compte : code exact, sinon prefixe le plus long."""
    code = (compte_code or "").strip()
    if not code:
        return None
    if code in COMPTE_LIBELLES:
        return COMPTE_LIBELLES[code]
    prefixes = [k for k in COMPTE_LIBELLES if k.endswith("*") and code.startswith(k[:-1])]
    if not prefixes:
        return None
    return COMPTE_LIBELLES[max(prefixes, key=len)]


def appliquer_libelles_compte(config: dict, compte_code: str) -> dict:
    """Copie de `config` ou les champs `libelle` et `unite` suivent la compta.

    - liste fermee a un seul libelle (ou une seule unite) -> champ `fixe` ;
    - liste fermee a plusieurs choix -> `select` ;
    - libelle libre -> `texte` avec `suggestions` (datalist alimentee par
      l'API `libelles/`) et les libelles recommandes ;
    - unite -> `select` limite aux unites du compte (UNITES_COURANTES sinon).
    Les champs deja fixes par la regle pour un compte absent de
    COMPTE_LIBELLES ne sont pas touches.
    """
    cfg = copy.deepcopy(config or {})
    regle = regle_libelle(compte_code)
    for ch in cfg.get("champs", []):
        code = ch.get("code")
        if code == "libelle":
            if regle is None:
                if ch.get("type") == "texte":
                    ch["suggestions"] = True
                continue
            libs = list(regle.get("libelles") or [])
            if not regle.get("libre") and len(libs) == 1:
                ch.update(type="fixe", fixe=libs[0], options=None, suggestions=False)
            elif not regle.get("libre") and libs:
                ch.update(type="select", fixe=None, options=[{"val": v} for v in libs],
                          suggestions=False)
            else:
                ch.update(type="texte", fixe=None, options=None, suggestions=True,
                          recommandes=libs)
            ch["liste_fermee"] = not regle.get("libre")
        elif code == "unite":
            if ch.get("type") == "fixe" and regle is None:
                continue
            unites = (regle or {}).get("unites") or UNITES_COURANTES
            if len(unites) == 1:
                ch.update(type="fixe", fixe=unites[0], options=None)
            else:
                ch.update(type="select", fixe=None, options=[{"val": u} for u in unites])
    return cfg


def verifier_libelle(compte_code: str, valeurs: dict) -> list[str]:
    """Avertissements si le libelle ou l'unite sortent de la liste du compte."""
    regle = regle_libelle(compte_code)
    if regle is None:
        return []
    out = []
    lib = str((valeurs or {}).get("libelle") or "").strip()
    libs = regle.get("libelles") or []
    if lib and not regle.get("libre") and _norm(lib) not in {_norm(v) for v in libs}:
        out.append(f"Libelle non autorise pour {compte_code} : {', '.join(libs)}")
    unite = str((valeurs or {}).get("unite") or "").strip()
    unites = regle.get("unites") or []
    if unite and unites and _norm(unite) not in {_norm(u) for u in unites}:
        out.append(f"Unite non autorisee pour {compte_code} : {', '.join(unites)}")
    return out


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def extraire_libelle(description: str):
    """'NIF PREST_ACME_Lavage moto_Fft_5000_...' -> ('Lavage moto', 'Fft') ; sinon None."""
    parts = [p.strip() for p in str(description or "").split("_")]
    if len(parts) < 3 or not _PREFIXE_FOURNISSEUR.match(parts[0]):
        return None
    lib = re.sub(r"\[[^\]]*\]", "", parts[2]).strip()
    if not lib or not re.search(r"[A-Za-zÀ-ÿ]", lib):
        return None
    unite = parts[3] if len(parts) > 3 else ""
    return lib, unite


def libelles_historiques(descriptions, *, q: str = "", limite: int = 30):
    """Libelles distincts (insensibles a la casse et aux accents), les plus
    frequents d'abord ; chaque libelle garde son orthographe la plus courante."""
    compteurs: dict = {}
    for desc in descriptions:
        ext = extraire_libelle(desc)
        if not ext:
            continue
        lib = ext[0][:1].upper() + ext[0][1:]
        cle = _norm(lib)
        compteurs.setdefault(cle, Counter())[lib] += 1
    nq = _norm(q)
    rows = []
    for cle, formes in compteurs.items():
        if nq and nq not in cle:
            continue
        rows.append({"val": formes.most_common(1)[0][0], "n": sum(formes.values())})
    rows.sort(key=lambda r: (-r["n"], r["val"]))
    return rows[:limite]


def suggestions_libelles(compte_code: str, descriptions, *, q: str = "", limite: int = 30):
    """Recommandes du compte en tete, puis historique ; sans doublon."""
    regle = regle_libelle(compte_code) or {}
    nq = _norm(q)
    vus = set()
    items = []
    for v in regle.get("libelles") or []:
        if nq and nq not in _norm(v):
            continue
        vus.add(_norm(v))
        items.append({"val": v, "n": 0, "recommande": True})
    if regle and not regle.get("libre"):
        return items  # liste fermee : rien d'autre
    for row in libelles_historiques(descriptions, q=q, limite=limite * 2):
        if _norm(row["val"]) in vus:
            for it in items:
                if _norm(it["val"]) == _norm(row["val"]):
                    it["n"] = row["n"]
            continue
        vus.add(_norm(row["val"]))
        items.append({**row, "recommande": False})
    return items[:limite]
