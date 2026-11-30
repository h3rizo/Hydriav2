"""Pointage d'un relevé volumétrique sur plusieurs écritures DiameX 707401 (facture réglée en plusieurs fois)."""
from decimal import Decimal

from django.db import transaction

from apps.billing.models import PointageReleveLigne
from apps.billing.models_pointage_ligne import choisir_ecriture_principale

from .pointage_ecritures import COMPTE_VOLUME, TOLERANCE, _money, _pointed_totals


class PointageMultiError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def _restant_ecriture(entry):
    """Montant de l'écriture pas encore couvert par des relevés (parts incluses)."""
    numero, base = str(entry.id_access).strip(), str(entry.prog).strip()
    _, deja = _pointed_totals({numero}).get(("releve", numero, base), (0, Decimal("0.00")))
    return _money(entry.montant_in) - deja


def valider_parts(releve, parts):
    """`parts` : [{'entry': BaseDiameX, 'montant': Decimal}]. Lève PointageMultiError si le découpage est invalide."""
    if str(releve.numeroDiameX or "").strip():
        raise PointageMultiError("Ce relevé est déjà pointé : annulez d'abord son pointage.")
    if releve.montant is None:
        raise PointageMultiError("Ce relevé n'a pas de montant facturé.")
    if len(parts) < 2:
        raise PointageMultiError("Au moins deux écritures sont nécessaires (sinon utilisez le pointage simple).")

    vus = set()
    for part in parts:
        entry = part["entry"]
        if (entry.compte_code or "") != COMPTE_VOLUME:
            raise PointageMultiError(f"L'écriture {entry.id} n'est pas du compte {COMPTE_VOLUME}.")
        if entry.id_access is None or not str(entry.prog or "").strip():
            raise PointageMultiError(f"L'écriture {entry.id} n'a pas d'ID DiameX ou de base (prog).")
        cle = (str(entry.id_access).strip(), str(entry.prog).strip())
        if cle in vus:
            raise PointageMultiError("La même écriture est sélectionnée deux fois.")
        vus.add(cle)
        if part["montant"] <= 0:
            raise PointageMultiError("Chaque part doit être strictement positive.")
        restant = _restant_ecriture(entry)
        if part["montant"] - restant > TOLERANCE:
            raise PointageMultiError(
                f"L'écriture {cle[0]}/{cle[1]} n'a que {restant} Ar disponible (part demandée : {part['montant']}).",
                restant=float(restant),
            )

    total = sum((p["montant"] for p in parts), Decimal("0"))
    ecart = total - _money(releve.montant)
    if abs(ecart) > TOLERANCE:
        raise PointageMultiError(
            f"Somme des parts ({total}) ≠ montant du relevé ({releve.montant}).",
            total_parts=float(total), montant_releve=float(releve.montant), ecart=float(ecart),
        )


def pointer_releve_multi(releve, parts, user=None):
    """Valide puis enregistre : une ligne par écriture + écriture principale recopiée sur le relevé."""
    valider_parts(releve, parts)

    candidats = [
        {"numero": str(p["entry"].id_access).strip(), "base": str(p["entry"].prog).strip(),
         "montant": p["montant"], "date": p["entry"].date_m}
        for p in parts
    ]
    principale = choisir_ecriture_principale(candidats)

    with transaction.atomic():
        for c in candidats:
            PointageReleveLigne.objects.create(
                releve=releve, numeroDiameX=c["numero"], baseDiameX=c["base"], montant=c["montant"],
                est_principale=c is principale,
                created_by=user if getattr(user, "pk", None) else None,
            )
        releve.numeroDiameX = principale["numero"]
        releve.baseDiameX = principale["base"]
        releve.save(update_fields=["numeroDiameX", "baseDiameX"])
    return principale, candidats


def depointer_releves(releves):
    """Vide le pointage (principal + lignes) des relevés donnés. Renvoie le nombre de lignes supprimées."""
    from apps.billing.models import Releve

    ids = [r.id for r in releves]
    with transaction.atomic():
        nb_lignes, _ = PointageReleveLigne.objects.filter(releve_id__in=ids).delete()
        Releve.objects.filter(id__in=ids).update(numeroDiameX=None, baseDiameX=None)
    return nb_lignes
