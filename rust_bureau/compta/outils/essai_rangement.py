# -*- coding: utf-8 -*-
"""Essaie le rangement des scans sur une COPIE d'une base, avec un faux serveur Hydria.

    python essai_rangement.py <copie.accde> <base de reference.accde> <moteur.exe> <dossier de travail> <dossier des scans> <AAAA-MM>

La base de reference (lue seulement) contient deja les liens attendus : ceux du moteur doivent etre les memes.
"""
import hashlib, json, os, shutil, subprocess, sys, threading
from http.server import ThreadingHTTPServer

import comparer_agent as commun


def ranger(moteur, base, scans, mois, travail, *suite):
    r = subprocess.run([moteur, 'ranger', f'http://127.0.0.1:{commun.PORT_SERVEUR}', scans, base, mois, os.path.join(travail, 'sauvegardes'), *suite],
                       capture_output=True, text=True, encoding='utf-8')
    return r.returncode, r.stdout, r.stderr


def liens(base, mois):
    c = commun.connexion(base); cur = c.cursor()
    cur.execute('SELECT ID, Scan FROM DATA WHERE Year(DateM) = ? AND Month(DateM) = ?', (int(mois[:4]), int(mois[5:])))
    lus = {i: (s or '').strip('#').replace('/', '\\').lower() for i, s in cur.fetchall()}
    c.close(); return lus


def main():
    source, reference, moteur, travail, scans, mois = sys.argv[1:7]
    commun.RETENIR = True
    shutil.rmtree(travail, ignore_errors=True); os.makedirs(travail)
    base = shutil.copy(source, os.path.join(travail, commun.NOM))
    # Une ligne sur deux perd son lien ; les autres le gardent alors que le fichier manque : les deux cas a reparer.
    c = commun.connexion(base)
    c.execute('UPDATE DATA SET Scan = NULL WHERE Year(DateM) = ? AND Month(DateM) = ? AND ID Mod 2 = 0', (int(mois[:4]), int(mois[5:])))
    c.commit(); c.close()
    empreinte = lambda f: hashlib.sha256(open(f, 'rb').read()).hexdigest()
    avant = empreinte(base)
    threading.Thread(target=ThreadingHTTPServer(('127.0.0.1', commun.PORT_SERVEUR), commun.FauxHydria).serve_forever, daemon=True).start()

    code, sortie, erreur = ranger(moteur, base, scans, mois, travail)
    commun.verdict('analyse', code == 0, erreur)
    apercu = json.loads(sortie)
    print('    ', {k: v if isinstance(v, (int, str)) else len(v) for k, v in apercu.items()}, 'sans justificatif :', [l['rec'] for l in apercu['sans_justificatif']], 'problemes :', apercu['problemes'])
    commun.verdict('analyse : base intacte, aucun fichier cree', empreinte(base) == avant and os.listdir(travail) == [commun.NOM], os.listdir(travail))

    code, sortie, erreur = ranger(moteur, base, scans, mois, travail, 'executer')
    commun.verdict('execution', code == 0, erreur)
    print('    ', ' '.join(sortie[sortie.rindex('\n{'):].split())[:600])
    commun.verdict('sauvegarde identique a la base de depart', [empreinte(os.path.join(travail, 'sauvegardes', f)) for f in os.listdir(os.path.join(travail, 'sauvegardes'))] == [avant])
    obtenus, attendus = liens(base, mois), liens(reference, mois)
    faux = {i: (s, attendus.get(i)) for i, s in obtenus.items() if s != attendus.get(i)}
    commun.verdict(f'{sum(map(bool, obtenus.values()))} liens identiques a la base de reference', not faux, faux)
    absents = [s for s in obtenus.values() if s and mois[:4] in s and not os.path.isfile(os.path.join(travail, s))]
    commun.verdict('chaque lien ouvre un fichier', not absents, absents[:5])
    code, sortie, erreur = ranger(moteur, base, scans, mois, travail, 'executer')
    commun.verdict('seconde execution : rien a faire', code != 0 and 'faire' in erreur, (sortie[-300:], erreur))

    # Un scan different deja en place : tout est refuse.
    victime = next(os.path.join(r, f) for r, _, fs in os.walk(travail) for f in fs if f.endswith('.pdf'))
    with open(victime, 'ab') as f: f.write(b'x')
    etat = empreinte(base)
    code, _, erreur = ranger(moteur, base, scans, mois, travail, 'executer')
    commun.verdict('scan different en place : refus, base intacte', code != 0 and 'mauvaise base' in erreur and empreinte(base) == etat, erreur)
    shutil.rmtree(travail)
    sys.exit(bool(commun.echecs))


if __name__ == '__main__':
    main()
