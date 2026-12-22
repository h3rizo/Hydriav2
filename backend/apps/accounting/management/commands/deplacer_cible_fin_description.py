"""
Met l'ouvrage / le magasin en fin de description dans les regles de saisie
guidee mode fournisseur, separe par un simple espace (demande du 2026-12-21).

Avant : NIF_Nom_Libelle_Unite_PU_Ouvrage_Reste
Apres : NIF_Nom_Libelle_Unite_PU_Reste Ouvrage   (ou ... Reste Magasin)

Seuls les segments conditionnels {"champ": "ouvrage", "si": "cible==ouvrage"}
sont deplaces : les formats normalises (forfaitaire, volume, recettes) ne
bougent pas. Idempotent. Simulation par defaut, --appliquer pour enregistrer.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounting.models_regles_saisie import RegleSaisieCompte
from apps.accounting.regles_saisie.seed_data import segments_cible_en_fin


def _est_cible(seg, code):
    return seg.get("champ") == code and seg.get("si") == f"cible=={code}"


def nouvelle_description(config):
    desc = list((config or {}).get("description") or [])
    codes = {c.get("code") for c in (config or {}).get("champs", [])}
    avec_ouvrage = any(_est_cible(s, "ouvrage") for s in desc)
    avec_magasin = "magasin" in codes
    if not avec_ouvrage and not avec_magasin:
        return None

    corps = []
    for seg in desc:
        if _est_cible(seg, "ouvrage") or _est_cible(seg, "magasin"):
            # retirer aussi le separateur qui le precedait
            if corps and "lit" in corps[-1] and set(str(corps[-1]["lit"])) <= {"_", " "}:
                corps.pop()
            continue
        corps.append(seg)
    nouveau = corps + segments_cible_en_fin(avec_ouvrage=avec_ouvrage, avec_magasin=avec_magasin)
    return None if nouveau == desc else nouveau


class Command(BaseCommand):
    help = "Ouvrage / magasin en fin de description (regles fournisseur), separe par un espace."

    def add_arguments(self, parser):
        parser.add_argument("--appliquer", action="store_true", help="Enregistrer (sinon simulation).")

    def handle(self, *args, **opts):
        appliquer = opts["appliquer"]
        modifiees = 0
        with transaction.atomic():
            for regle in RegleSaisieCompte.objects.filter(mode="fournisseur").order_by("compte_cible"):
                nouveau = nouvelle_description(regle.config)
                if nouveau is None:
                    continue
                modifiees += 1
                self.stdout.write(f"[INFO] {regle.compte_cible} (org {regle.organisation_id})")
                if appliquer:
                    config = dict(regle.config)
                    config["description"] = nouveau
                    regle.config = config
                    regle.save(update_fields=["config"])
        etat = "modifiees" if appliquer else "a modifier (simulation, --appliquer pour enregistrer)"
        self.stdout.write(f"[OK] {modifiees} regle(s) {etat}.")
