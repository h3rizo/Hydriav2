"""
Construit les fichiers a envoyer au VPS pour la mise a jour "correction des ecritures de
l'archive + classement par le montant".

Principe : on ne remplace jamais un fichier partage par la copie locale (elle contient le
travail d'autres sessions, parfois non deploye). On PART DE LA COPIE DU SERVEUR et on y
insere uniquement les ajouts de cette fonctionnalite, avec des points d'ancrage verifies
(chacun doit etre trouve exactement une fois, sinon arret).

    python construire.py <dossier copies serveur> <dossier sortie>
Les fichiers qui n'existent que de mon cote (modeles, vue, gabarit, migration) viennent de git
(commit d6c58f9).
"""
import io
import os
import subprocess
import sys

ICI = os.path.dirname(os.path.abspath(__file__))
RACINE = os.path.abspath(os.path.join(ICI, '..', '..'))
COMMIT = 'd6c58f9'  # derniere version commitee des fichiers propres a la fonctionnalite


def lire(chemin):
    with io.open(chemin, encoding='utf-8', newline='') as f:
        return f.read().replace('\r\n', '\n')


def ecrire(chemin, texte):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with io.open(chemin, 'w', encoding='utf-8', newline='\n') as f:
        f.write(texte)


def remplacer(texte, ancien, nouveau, nom):
    n = texte.count(ancien)
    if n != 1:
        raise SystemExit(f"ARRET : point d'ancrage '{nom}' trouve {n} fois (1 attendu). Le fichier du serveur a change.")
    return texte.replace(ancien, nouveau, 1)


def depuis_git(chemin_depot):
    out = subprocess.run(['git', 'show', f'{COMMIT}:backend/{chemin_depot}'], cwd=RACINE,
                         capture_output=True, text=True, encoding='utf-8')
    if out.returncode:
        raise SystemExit(f'ARRET : git show {COMMIT}:{chemin_depot} : {out.stderr}')
    return out.stdout.replace('\r\n', '\n')


# ---------------------------------------------------------------- patchs
def patch_urls(t):
    t = remplacer(t, 'from .views_historique import historique_compta\n',
                  'from .views_historique import historique_compta, modifier_ecriture_historique\n', 'import views_historique')
    ancre = "    path('historique-avant-2025/', historique_compta, name='historique_compta'),\n"
    return remplacer(t, ancre, ancre + "    path('historique-avant-2025/<uuid:ecriture_id>/modifier/', "
                     "modifier_ecriture_historique, name='historique_modifier'),\n", 'route historique')


def patch_bp(t):
    if 'classer_type_paiement_historique' in t:
        raise SystemExit("ARRET : bp_comptabilite.py contient deja la regle du montant.")
    if 'from decimal import Decimal\n' not in t:
        t = remplacer(t, 'from datetime import date\n', 'from datetime import date\nfrom decimal import Decimal\n', 'import date')
    regle = '''SEUIL_INSTALLATION_HISTORIQUE = Decimal('100000')


def classer_type_paiement_historique(ecriture):
    """Type d'une écriture de la compta historique (avant 2025).

    Les libellés d'avant 2025 n'ont pas de format uniforme : le montant décide.
    Plus de 100 000 Ar = paiement d'installation BP ; en dessous = paiement de demande
    (droit sur demande, acompte...). Net = crédit - débit.
    """
    net = ecriture.credit - ecriture.debit
    return TYPE_INSTALLATION if net > SEUIL_INSTALLATION_HISTORIQUE else TYPE_DEMANDE


'''
    t = remplacer(t, 'def classer_type_paiement(type_paiement):', regle + 'def classer_type_paiement(type_paiement):', 'def classer_type_paiement')
    t = remplacer(t, 'type_paiement = classer_type_paiement(ecriture.libelle)',
                  'type_paiement = classer_type_paiement_historique(ecriture)', 'type ecriture historique')
    return remplacer(
        t, "        'historique': True,\n        'id_access': '',",
        "        'historique': True,\n        'historique_id': str(ecriture.id),\n"
        "        'numero_ouvrage': ecriture.ancien_numero_ouvrage,\n"
        "        'numero_pdo': ecriture.ancien_numero_pdo,\n"
        "        'modifie': bool(ecriture.modifie_le),\n        'id_access': '',", '_ligne_historique')


def patch_demandes_bp(t):
    if 'histoBtn' in t:
        raise SystemExit("ARRET : demandes_bp.html contient deja les boutons de correction.")
    a1 = ("${peutModifierLibelle ? `<button class=\"btn btn-xs btn-warning\" onclick=\"openEdit(${i})\">"
          "<i class=\"fas fa-pen mr-1\"></i>Modifier</button>` : ''}")
    b1 = ("${peutModifierLibelle ? (r.historique ? histoBtn(r) : `<button class=\"btn btn-xs btn-warning\" onclick=\"openEdit(${i})\">"
          "<i class=\"fas fa-pen mr-1\"></i>Modifier</button>`) : ''}")
    a2 = ("${peutModifierLibelle ? `<button class=\"btn btn-warning btn-sm\" onclick=\"document.getElementById('modal-details').close(); openEdit(${i})\">"
          "<i class=\"fas fa-pen mr-1\"></i>Modifier le libellé</button>` : ''}")
    b2 = ("${peutModifierLibelle ? (r.historique ? histoBtn(r, 'btn-sm', true) : `<button class=\"btn btn-warning btn-sm\" onclick=\"document.getElementById('modal-details').close(); openEdit(${i})\">"
          "<i class=\"fas fa-pen mr-1\"></i>Modifier le libellé</button>`) : ''}")
    a3 = "<th>Libellé</th></tr></thead><tbody>`"
    b3 = "<th>Libellé</th><th></th></tr></thead><tbody>`"
    a4 = "</td></tr>`).join('') + '</tbody></table></div>';"
    b4 = "</td><td>${peutModifierLibelle && l.historique ? histoBtn(l) : ''}</td></tr>`).join('') + '</tbody></table></div>';"
    for nom, a, b in (('bouton ligne', a1, b1), ('bouton details', a2, b2), ('entete tableau', a3, b3), ('cellule tableau', a4, b4)):
        t = remplacer(t, a, b, nom)
    bloc = lire(os.path.join(ICI, 'bloc_demandes_bp.html'))
    fin = t.rstrip().rfind('{% endblock %}')
    if fin < 0 or t[fin:].strip() != '{% endblock %}':
        raise SystemExit("ARRET : fin de demandes_bp.html inattendue.")
    return t[:fin] + bloc + t[fin:]


def main(src, sortie):
    for nom, fonction, destination in (
        ('urls.py', patch_urls, 'apps/accounting/urls.py'),
        ('bp_comptabilite.py', patch_bp, 'apps/billing/bp_comptabilite.py'),
        ('demandes_bp.html', patch_demandes_bp, 'templates/billing/demandes_bp.html'),
    ):
        ecrire(os.path.join(sortie, destination), fonction(lire(os.path.join(src, nom))))
        print('construit (copie serveur + mes ajouts)', destination)
    for chemin in ('apps/accounting/views_historique.py', 'apps/accounting/models_historique.py',
                   'templates/accounting/historique_compta.html',
                   'apps/accounting/migrations/0040_ecriturehistorique_modification.py'):
        ecrire(os.path.join(sortie, chemin), depuis_git(chemin))
        print(f'depuis git {COMMIT}                       ', chemin)


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
