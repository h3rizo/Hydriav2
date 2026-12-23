# -*- coding: utf-8 -*-
"""Range des justificatifs scannes et les rattache aux ecritures DiameX d'un mois.

Les scans sont nommes avec le numero Rec (3.pdf, 149.pdf, 207,01.pdf). Pour chacun :
1. copie dans <dossier de la base>\\<Prog>.Scan\\<annee>-<mois>\\<Prog>.<annee>-<mois>.<Rec>.pdf ;
2. chemin relatif (.\\<Prog>.Scan\\...) ecrit dans DATA.Scan du fichier Access ;
3. envoi au serveur dans le scan cloud de l'ecriture (BaseDiameX.scan_importe) :
   l'import DiameX suivant voit qu'il existe deja et ne le renvoie pas.

Sans --executer, rien n'est modifie : l'outil affiche seulement ce qu'il ferait.
Il peut etre relance sans risque : ce qui est deja fait est laisse tel quel, un scan
deja renseigne dans Access ou deja present dans le dossier n'est jamais remplace.

    python ranger_scans_diamex.py "C:\\...\\scan decembre" --base "G:\\...\\DiameX.accde" --mois 2026-12
    python ranger_scans_diamex.py ... --exclure 142,218 --executer

Sans argument (ou via RANGER_SCANS_DIAMEX.bat), l'outil pose les questions.
"""
import argparse
import hashlib
import os
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

ICI = os.path.dirname(os.path.abspath(__file__))
EXTENSIONS = ('.pdf', '.tif', '.tiff', '.jpg', '.jpeg', '.png')
DOSSIER_SAUVEGARDES = os.path.join(os.path.expanduser('~'), 'Documents', 'Sauvegardes DiameX')


def lire_rec(texte):
    """'149' ou '207,01' -> Decimal ; None si ce n'est pas un numero Rec."""
    texte = str(texte if texte is not None else '').strip().replace(',', '.')
    if not re.fullmatch(r'\d+(\.\d{1,2})?', texte):
        return None
    return Decimal(texte).quantize(Decimal('0.01'))


def rec_access(valeur):
    """Rec d'Access (nombre flottant) -> Decimal a 2 decimales."""
    return None if valeur is None else Decimal(str(round(float(valeur), 2))).quantize(Decimal('0.01'))


def format_rec(rec):
    """Rec dans un nom de fichier : 149, ou 207,01 pour une ligne 00SPLIT (usage DiameX)."""
    return str(int(rec)) if rec == rec.to_integral_value() else str(rec).replace('.', ',')


def chemin_relatif(prog, annee, mois, rec, extension):
    periode = f'{annee}-{mois}'
    return f'.\\{prog}.Scan\\{periode}\\{prog}.{periode}.{format_rec(rec)}{extension.lower()}'


def normaliser_lien(valeur):
    return str(valeur or '').strip().strip('#').replace('/', '\\').casefold()


def besoin_scan(ligne):
    """Meme regle que Hydria : les lignes 00BOOK et 00PERS n'exigent pas de justificatif."""
    cat = str(ligne['cat'] or '')
    return '00BOOK' not in cat and '00PERS' not in cat


def empreinte(chemin):
    h = hashlib.sha256()
    with open(chemin, 'rb') as f:
        for bloc in iter(lambda: f.read(1024 * 1024), b''):
            h.update(bloc)
    return h.hexdigest()


def lister_scans(dossier):
    """Renvoie ({rec: chemin}, [problemes]) pour les fichiers du dossier."""
    scans, problemes = {}, []
    for nom in sorted(os.listdir(dossier)):
        chemin = os.path.join(dossier, nom)
        base, extension = os.path.splitext(nom)
        if not os.path.isfile(chemin) or extension.lower() not in EXTENSIONS:
            continue
        rec = lire_rec(base)
        if rec is None:
            problemes.append(f"{nom} : le nom n'est pas un numero Rec")
        elif rec in scans:
            problemes.append(f'{nom} : Rec {format_rec(rec)} deja fourni par {os.path.basename(scans[rec])}')
        elif os.path.getsize(chemin) == 0:
            problemes.append(f'{nom} : fichier vide')
        else:
            if extension.lower() == '.pdf':
                with open(chemin, 'rb') as f:
                    if f.read(1024).lstrip()[:5] != b'%PDF-':
                        problemes.append(f"{nom} : ce n'est pas un PDF valide")
                        continue
            scans[rec] = chemin
    return scans, problemes


def construire_plan(lignes, scans, empreintes, annee, mois, exclus=(), identiques_ok=False):
    """Associe les scans aux lignes du mois, sans rien ecrire.

    lignes : dicts id, rec (Decimal), prog, cat, pers, description, scan.
    Une ligne 00SPLIT (149.01) sans fichier propre prend le scan du Rec entier (149).
    """
    plan = {'rattacher': [], 'deja': [], 'autre_lien': [], 'sans_ligne': [],
            'identiques': [], 'exclus': [], 'sans_scan': [], 'erreurs': []}
    exclus = set(exclus)
    plan['exclus'] = sorted(r for r in scans if r in exclus)

    groupes = defaultdict(list)
    for rec in scans:
        if rec not in exclus:
            groupes[empreintes[rec]].append(rec)
    if not identiques_ok:
        plan['identiques'] = sorted(sorted(g) for g in groupes.values() if len(g) > 1)
    retenus = {r for r in scans if r not in exclus} - {r for g in plan['identiques'] for r in g}

    servis = set()
    for ligne in lignes:
        rec = ligne['rec']
        if rec is None:
            continue
        entier = Decimal(int(rec)).quantize(Decimal('0.01'))
        source = rec if rec in scans else entier if entier in scans else None
        if source is not None:
            servis.add(source)
        if source not in retenus:
            if besoin_scan(ligne) and not normaliser_lien(ligne['scan']):
                plan['sans_scan'].append(ligne)
            continue
        prog = str(ligne['prog'] or '').strip()
        if not prog or re.search(r'[\\/:*?"<>|]', prog):
            plan['erreurs'].append(f"ligne {ligne['id']} (Rec {format_rec(rec)}) : Prog vide ou invalide")
            continue
        lien = chemin_relatif(prog, annee, mois, source, os.path.splitext(scans[source])[1])
        element = {'ligne': ligne, 'rec_scan': source, 'source': scans[source], 'lien': lien}
        actuel = normaliser_lien(ligne['scan'])
        if not actuel:
            plan['rattacher'].append(element)
        elif actuel == normaliser_lien(lien):
            plan['deja'].append(element)
        else:
            plan['autre_lien'].append(element)
    plan['sans_ligne'] = sorted(r for r in scans if r not in servis and r not in exclus)
    return plan


def chemin_absolu(base, lien):
    return os.path.normpath(os.path.join(os.path.dirname(base), lien[2:]))


def scans_differents(base, plan):
    """Rec deja rattaches dont le fichier en place n'a pas la taille du scan fourni.

    Les Rec se recoupent d'une base et d'un mois a l'autre : des fichiers differents
    signalent presque toujours une mauvaise base ou un mauvais mois.
    """
    differents = set()
    for e in plan['deja'] + plan['rattacher']:
        cible = chemin_absolu(base, e['lien'])
        if os.path.exists(cible) and os.path.getsize(cible) != os.path.getsize(e['source']):
            differents.add(e['rec_scan'])
    return sorted(differents)


# --- Access -----------------------------------------------------------------

def connexion(base, lecture_seule=False):
    import pyodbc
    return pyodbc.connect(
        r'DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};' + f'DBQ={base};', readonly=lecture_seule)


def lire_lignes(base, annee, mois):
    debut = datetime(annee, mois, 1)
    fin = datetime(annee + mois // 12, mois % 12 + 1, 1)
    conn = connexion(base, lecture_seule=True)
    try:
        curseur = conn.cursor()
        curseur.execute(
            'SELECT [ID], [Rec], [Prog], [Cat], [PERS], [Description], [Scan] FROM [DATA] '
            'WHERE [DateM] >= ? AND [DateM] < ? ORDER BY [Rec], [ID]', (debut, fin))
        return [{'id': int(r[0]), 'rec': rec_access(r[1]), 'prog': r[2], 'cat': r[3], 'pers': r[4],
                 'description': r[5], 'scan': r[6]} for r in curseur.fetchall()]
    finally:
        conn.close()


def ecrire_liens(base, elements):
    """Renseigne DATA.Scan, uniquement sur les lignes ou il est vide. Tout ou rien."""
    conn = connexion(base)
    try:
        curseur = conn.cursor()
        for e in elements:
            curseur.execute(
                "UPDATE [DATA] SET [Scan] = ? WHERE [ID] = ? AND ([Scan] IS NULL OR [Scan] = '')",
                (e['lien'], e['ligne']['id']))
            if curseur.rowcount != 1:
                raise ValueError(f"ligne {e['ligne']['id']} (Rec {format_rec(e['ligne']['rec'])}) "
                                 'modifiee entre-temps dans Access')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --- Copie et envoi ---------------------------------------------------------

def sauvegarder(base):
    os.makedirs(DOSSIER_SAUVEGARDES, exist_ok=True)
    nom, extension = os.path.splitext(os.path.basename(base))
    cible = os.path.join(DOSSIER_SAUVEGARDES, f'{nom}.{datetime.now():%Y%m%d-%H%M%S}{extension}')
    shutil.copy2(base, cible)
    if os.path.getsize(cible) != os.path.getsize(base):
        raise IOError('sauvegarde de la base incomplete')
    return cible


def copier(source, cible, attendu):
    """Copie verifiee ; un fichier different deja en place n'est jamais remplace."""
    if os.path.exists(cible):
        if empreinte(cible) != attendu:
            raise FileExistsError(f'{os.path.basename(cible)} existe deja avec un autre contenu')
        return False
    os.makedirs(os.path.dirname(cible), exist_ok=True)
    provisoire = cible + '.part'
    shutil.copyfile(source, provisoire)
    if empreinte(provisoire) != attendu:
        os.remove(provisoire)
        raise IOError(f'copie incorrecte de {os.path.basename(source)}')
    os.rename(provisoire, cible)
    return True


def absents_du_serveur(base, elements):
    """Elements dont le scan cloud n'existe pas (ou pas encore) dans Hydria."""
    if not elements:
        return []
    os.chdir(ICI)  # config_import.ini est lu dans le dossier courant
    import diamex_local_agent as agent
    cibles = [{'id_access': e['ligne']['id'], 'scan_value': e['lien'],
               'local_extension': os.path.splitext(e['lien'])[1]} for e in elements]
    presents = agent.fetch_existing_imported_scan_ids(os.path.basename(base), cibles)
    return [e for e in elements if e['ligne']['id'] not in presents]


def envoyer(base, elements):
    """Envoie les scans au serveur ; renvoie les elements qui n'y sont pas a la fin."""
    os.chdir(ICI)
    import diamex_local_agent as agent

    nom = os.path.basename(base)
    lignes = [{'ID': e['ligne']['id'], 'Scan': e['lien']} for e in elements]

    def suivi(infos):
        if infos.get('stage') == 'uploaded':
            print(f"   {infos.get('uploaded_so_far')} / {infos.get('total_to_upload')} envoye(s)", flush=True)
        elif infos.get('stage') in ('retry', 'error'):
            print(f"   [WARNING] {infos.get('error')}", flush=True)

    resultat = agent.upload_scans_to_django(base, nom, lignes, progress_callback=suivi)
    for erreur in resultat.get('errors') or []:
        print(f'   [WARNING] {erreur}')
    return resultat, absents_du_serveur(base, elements)


# --- Affichage --------------------------------------------------------------

def recs(valeurs):
    return ', '.join(format_rec(r) for r in valeurs)


def afficher_plan(plan, problemes, nb_scans):
    lies = {e['rec_scan'] for e in plan['rattacher']}
    print(f'\n{nb_scans} scan(s) reconnu(s)')
    print(f"[OK] A rattacher : {len(lies)} scan(s) sur {len(plan['rattacher'])} ligne(s)")
    if 0 < len(lies) <= 30:
        print(f'     Rec {recs(sorted(lies))}')
    if plan['deja']:
        print(f"[OK] Deja rattaches : {len(plan['deja'])} ligne(s)")
    for g in plan['identiques']:
        print(f'[WARNING] Fichiers identiques, laisses de cote : Rec {recs(g)}. '
              'Ouvrir le scan, puis --exclure le(s) mauvais numero(s)')
    if plan['exclus']:
        print(f"[INFO] Exclus a la demande : Rec {recs(plan['exclus'])}")
    if plan['sans_ligne']:
        print(f"[WARNING] Aucune ligne ce mois-ci pour : Rec {recs(plan['sans_ligne'])}")
    for e in plan['autre_lien']:
        print(f"[WARNING] Rec {format_rec(e['ligne']['rec'])} (ID {e['ligne']['id']}) a deja un autre scan, "
              f"laisse tel quel : {e['ligne']['scan']}")
    for p in problemes + plan['erreurs']:
        print(f'[WARNING] {p}')
    if plan['sans_scan']:
        print(f"[INFO] {len(plan['sans_scan'])} ligne(s) exigeant un justificatif restent sans scan :")
        for ligne in plan['sans_scan']:
            print(f"   Rec {format_rec(ligne['rec'])} - {str(ligne['description'] or '')[:90]}")


def executer(base, plan, empreintes, envoi=True):
    a_lier = plan['rattacher']
    if a_lier:
        print(f'\n[1/3] Sauvegarde de la base : {sauvegarder(base)}')
        copies = {}
        for e in a_lier:
            copies.setdefault(e['lien'], (e['source'], empreintes[e['rec_scan']]))
        nouveaux = sum(copier(src, chemin_absolu(base, lien), h) for lien, (src, h) in copies.items())
        print(f'      {nouveaux} scan(s) copie(s), {len(copies) - nouveaux} deja en place')
        print('[2/3] Ecriture du champ Scan dans Access')
        ecrire_liens(base, a_lier)
        print(f'      {len(a_lier)} ligne(s) renseignee(s)')
    else:
        print('\n[1-2/3] Rien a copier ni a ecrire dans Access')
    if not envoi:
        print('[3/3] Envoi au serveur non demande')
        return []
    tous = a_lier + plan['deja']
    print(f'[3/3] Envoi au serveur ({len(tous)} ligne(s))', flush=True)
    resultat, absents = envoyer(base, tous)
    print(f"      {resultat.get('uploaded', 0)} envoye(s), {resultat.get('skipped_existing', 0)} deja present(s)")
    if absents:
        print(f"[WARNING] Pas encore dans Hydria : Rec {recs(e['ligne']['rec'] for e in absents)}")
        print('          (ligne pas encore importee, ou envoi echoue : importer le mois puis relancer cet outil)')
    return absents


# --- Point d'entree ---------------------------------------------------------

def demander_base():
    os.chdir(ICI)
    import import_diamex_portable as portable
    portable.VERBOSE = False
    fichiers = [f for f in portable.recuperer_fichiers_depuis_api() if os.path.exists(f['path'])]
    chemins = list(dict.fromkeys(f['path'] for f in fichiers))
    for i, chemin in enumerate(chemins, 1):
        print(f'  {i}. {os.path.basename(chemin)}')
    choix = input('Base DiameX (numero ou chemin complet) : ').strip().strip('"')
    return chemins[int(choix) - 1] if choix.isdigit() and 0 < int(choix) <= len(chemins) else choix


def lire_exclus(texte):
    """'142,218 207.01' -> Rec (virgule = separateur, point = decimales)."""
    exclus = set()
    for morceau in re.split(r'[,;\s]+', texte or ''):
        if morceau:
            rec = lire_rec(morceau)
            if rec is None:
                raise ValueError(f'Rec a exclure invalide : {morceau}')
            exclus.add(rec)
    return exclus


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    p = argparse.ArgumentParser(description='Range les scans et les rattache aux ecritures DiameX.')
    p.add_argument('dossier', nargs='?', help='dossier des scans nommes <Rec>.pdf')
    p.add_argument('--base', help='fichier Access DiameX')
    p.add_argument('--mois', help='mois comptable, AAAA-MM')
    p.add_argument('--exclure', default='', help='Rec a ignorer, ex. 142,218')
    p.add_argument('--identiques-ok', action='store_true', help='accepter des scans de contenu identique')
    p.add_argument('--sans-envoi', action='store_true', help='ne pas envoyer les scans au serveur')
    p.add_argument('--executer', action='store_true', help='faire les modifications (sinon simulation)')
    args = p.parse_args(argv)
    questions = not (args.dossier and args.base and args.mois)

    dossier = args.dossier or input('Dossier des scans : ').strip().strip('"')
    dossier = os.path.abspath(dossier)
    if not os.path.isdir(dossier):
        print(f'[ERROR] Dossier introuvable : {dossier}')
        return 1
    base = args.base or demander_base()
    if not os.path.isfile(base):
        print(f'[ERROR] Base introuvable : {base}')
        return 1
    base = os.path.abspath(base)
    periode = re.fullmatch(r'(20\d\d)-(\d{1,2})', args.mois or input('Mois comptable (AAAA-MM) : ').strip())
    if not periode or not 1 <= int(periode.group(2)) <= 12:
        print('[ERROR] Mois invalide, format attendu : AAAA-MM')
        return 1
    annee, mois = int(periode.group(1)), int(periode.group(2))
    try:
        exclus = lire_exclus(args.exclure)
    except ValueError as exc:
        print(f'[ERROR] {exc}')
        return 1

    print(f'Scans : {dossier}\nBase  : {os.path.basename(base)}\nMois  : {annee}-{mois:02d}')
    scans, problemes = lister_scans(dossier)
    empreintes = {rec: empreinte(chemin) for rec, chemin in scans.items()}
    lignes = lire_lignes(base, annee, mois)
    plan = construire_plan(lignes, scans, empreintes, annee, mois, exclus, args.identiques_ok)
    afficher_plan(plan, problemes, len(scans))

    differents = scans_differents(base, plan)
    if differents:
        print(f'[ERROR] {len(differents)} scan(s) deja en place ont un autre contenu : Rec {recs(differents)}')
        print('        Mauvaise base ou mauvais mois ? Sinon, ajouter ces Rec a --exclure. Rien n\'a ete modifie')
        return 1
    if questions and not args.executer:
        if plan['identiques']:
            reponse = input('\nRec a exclure parmi les fichiers identiques (vide = tous laisses de cote) : ')
            if reponse.strip():
                exclus |= lire_exclus(reponse)
                plan = construire_plan(lignes, scans, empreintes, annee, mois, exclus, args.identiques_ok)
                afficher_plan(plan, problemes, len(scans))
    a_envoyer = []
    if not args.sans_envoi:
        a_envoyer = plan['rattacher'] + absents_du_serveur(base, plan['deja'])
        if a_envoyer:
            liste = sorted({e['ligne']['rec'] for e in a_envoyer})
            print(f"[OK] A envoyer au serveur : {len(liste)} Rec" + (f' ({recs(liste)})' if len(liste) <= 30 else ''))
    if not plan['rattacher'] and not a_envoyer:
        print('\n[OK] Rien a faire : tout est deja range, lie et envoye')
        return 0
    if questions and not args.executer:
        reponse = ''
        while reponse not in ('oui', 'o', 'non', 'n'):
            reponse = input("\nRien n'est encore fait. Lancer maintenant ? Taper oui ou non, puis Entree : ").strip().lower()
        args.executer = reponse in ('oui', 'o')
    if not args.executer:
        print("\n[WARNING] RIEN N'A ETE FAIT : ni copie, ni lien dans Access, ni envoi au serveur")
        return 0
    try:
        absents = executer(base, plan, empreintes, envoi=not args.sans_envoi)
    except Exception as exc:
        print(f'[ERROR] {exc}')
        return 1
    print('[OK] Termine')
    return 2 if absents else 0


if __name__ == '__main__':
    sys.exit(main())
