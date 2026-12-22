"""Regles de modification des lignes DiameX, valables dans tout Hydria.

- ligne pointee (Match renseigne) : montants figes et suppression interdite ;
- ligne validee (Validation = 1.RP ou 2.RAF) : montants figes.

Les memes regles sont appliquees par l'agent DIAMEX sur le fichier Access
(diamex_access_rapprochement.verifier_modification), qui fait foi : la copie
Hydria peut dater du dernier import.
"""

VALIDATIONS_FIGEES = ('1.RP', '2.RAF')
CHAMPS_MONTANT = ('montant_in', 'montant_out')


def est_validee(validation):
    return str(validation or '').strip().upper() in VALIDATIONS_FIGEES


def est_pointee(match):
    return match not in (None, '', 0)


def raison_montants_figes(ligne):
    """Texte expliquant pourquoi les montants ne peuvent plus changer, '' sinon."""
    if est_pointee(getattr(ligne, 'match', None)):
        return f"ligne pointée (Match {ligne.match})"
    if est_validee(getattr(ligne, 'validation', None)):
        return f"ligne validée ({str(ligne.validation).strip()})"
    return ''


def raison_suppression_interdite(ligne):
    if est_pointee(getattr(ligne, 'match', None)):
        return f"ligne pointée (Match {ligne.match})"
    return ''


def verifier_modification(ligne, champs):
    """Leve ValueError si ``champs`` (noms de champs Hydria modifies) touche un montant fige."""
    if any(c in CHAMPS_MONTANT for c in champs):
        raison = raison_montants_figes(ligne)
        if raison:
            raise ValueError(f"Montant non modifiable : {raison}.")


def verifier_suppression(ligne):
    raison = raison_suppression_interdite(ligne)
    if raison:
        raise ValueError(f"Suppression interdite : {raison}.")
