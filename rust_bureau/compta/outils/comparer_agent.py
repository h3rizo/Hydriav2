# -*- coding: utf-8 -*-
"""Compare le moteur Rust a l'agent Python sur des COPIES d'une base DiameX, avec un faux serveur Hydria.

    python comparer_agent.py <copie.accde> <moteur.exe> <dossier de travail> [dossier de scans] [classeur historique.xlsx]

Les deux recoivent les memes demandes. On compare les reponses, ce qui part au serveur et le contenu final des bases.
"""
import json, os, shutil, subprocess, sys, threading, time, urllib.error, urllib.request
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pyodbc

ICI = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.normpath(os.path.join(ICI, '..', '..', '..', 'backend'))
PORT_SERVEUR, PORTS = 9100, {'python': 8771, 'rust': 8772}
NOM = 'DiameX essai.accde'
recus, presents, echecs = {'python': [], 'rust': []}, set(), []
RETENIR = False  # essai du rangement : le faux serveur garde les scans recus


class FauxHydria(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        corps = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        nature = self.headers.get('Content-Type', '')
        champs, fichiers = {}, {}
        if nature.startswith('application/json'):
            champs = json.loads(corps)
        elif nature.startswith('multipart/'):
            m = BytesParser(policy=HTTP).parsebytes(b'Content-Type: ' + nature.encode() + b'\r\n\r\n' + corps)
            for p in m.iter_parts():
                nom, fichier = p.get_param('name', header='content-disposition'), p.get_filename()
                contenu = p.get_payload(decode=True)
                if fichier: fichiers[nom] = (fichier, p.get_content_type(), contenu)
                else: champs[nom] = contenu.decode('utf-8')
        else:
            champs = {k: v[0] for k, v in parse_qs(corps.decode(), keep_blank_values=True).items()}
        qui = 'rust' if 'HydriaCompta' in self.headers.get('User-Agent', '') else 'python'
        recus[qui].append((self.path, champs, fichiers))
        rep = {'success': True}
        if 'status' in self.path: rep['existing_ids'] = sorted(presents)
        if 'upload' in self.path:
            rep.update(uploaded=len(fichiers), errors=[])
            if RETENIR: presents.update(d['id_access'] for d in json.loads(champs['scans_metadata']))
        if 'import-from' in self.path: rep.update(message='ok', stats={'n': len(json.loads(champs['data_rows']))})
        texte = json.dumps(rep).encode()
        self.send_response(200); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(texte))); self.end_headers(); self.wfile.write(texte)


def connexion(base):
    return pyodbc.connect(r'DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=' + base + ';')


def appeler(qui, route, corps=None, origine='https://compta.hydria.mg'):
    r = urllib.request.Request(f'http://127.0.0.1:{PORTS[qui]}{route}', headers={'Content-Type': 'application/json', 'Origin': origine},
                               data=None if corps is None else json.dumps(corps).encode())
    try:
        with urllib.request.urlopen(r, timeout=300) as rep: return rep.status, rep.read()
    except urllib.error.HTTPError as e: return e.code, e.read()


def verdict(nom, ok, detail=''):
    print(('[OK] ' if ok else '[ERROR] ') + nom + ('' if ok else ' : ' + str(detail)[:1500]), flush=True)
    if not ok: echecs.append(nom)


def neutre(v, base):
    """Retire ce qui differe forcement : dossiers de travail, horodatages."""
    if isinstance(v, dict): return {k: neutre(x, base) for k, x in v.items() if k not in ('timestamp', 'started_at', 'updated_at', 'backup')}
    if isinstance(v, list): return [neutre(x, base) for x in v]
    # Le moteur Rust ecrit ses messages avec les accents.
    return v.replace(os.path.dirname(base), '<base>').replace('creer', 'créer') if isinstance(v, str) else v


def contenu(base):
    c = connexion(base); cur = c.cursor(); tout = {}
    for t in ('DATA', 'SoldesReels', 'Tiers'):
        cur.execute(f'SELECT * FROM [{t}]')
        cols = [d[0] for d in cur.description]
        # DateInput est l'heure de l'ecriture : seule sa presence compte.
        tout[t] = {tuple(bool(v) if n == 'DateInput' else v for n, v in zip(cols, l)) for l in cur.fetchall()}
    c.close(); return tout


def main():
    source, moteur, travail = sys.argv[1:4]
    scans = sys.argv[4] if len(sys.argv) > 4 else None
    classeur = sys.argv[5] if len(sys.argv) > 5 else None
    shutil.rmtree(travail, ignore_errors=True)
    bases, histo = {}, {}
    for qui in PORTS:
        os.makedirs(f'{travail}/{qui}/historique')
        bases[qui] = os.path.normpath(shutil.copy(source, f'{travail}/{qui}/{NOM}'))
        histo[qui] = os.path.normpath(f'{travail}/{qui}/historique')
        if classeur: shutil.copy(classeur, histo[qui])
    threading.Thread(target=ThreadingHTTPServer(('127.0.0.1', PORT_SERVEUR), FauxHydria).serve_forever, daemon=True).start()
    with open(f'{travail}/config_import.ini', 'w') as f:
        f.write(f'[SERVEUR]\nDJANGO_URL=http://127.0.0.1:{PORT_SERVEUR}\nSCAN_API_URL=http://127.0.0.1:{PORT_SERVEUR}\nAGENT_TOKEN=essai\n[OPTIONS]\nTIMEOUT=300\n[AGENT]\nPORT={PORTS["python"]}\n')
    lanceur = f'import sys; sys.path.insert(0, {BACKEND!r}); import diamex_local_agent as a; a.HISTORIQUE_DIR = {histo["python"]!r}; a.main()'
    journal = open(f'{travail}/agent.log', 'w')
    procs = [subprocess.Popen([sys.executable, '-c', lanceur], cwd=travail, stdout=journal, stderr=journal),
             subprocess.Popen([moteur, 'serveur', str(PORTS['rust']), f'http://127.0.0.1:{PORT_SERVEUR}', histo['rust']], stdout=journal, stderr=journal)]
    try:
        for qui in PORTS:
            for _ in range(60):
                try: appeler(qui, '/health'); break
                except OSError: time.sleep(0.5)
        essais(bases, histo, scans, classeur)
    finally:
        for p in procs: p.terminate()
    print(f'\n{len(echecs)} ecart(s)' + (' : ' + ', '.join(echecs) if echecs else ''))
    sys.exit(bool(echecs))


def essais(bases, histo, scans, classeur):
    def deux(nom, route, corps, codes_seuls=False, reussit=True):
        r = {}
        for qui, b in bases.items():
            demande = json.loads(json.dumps(corps).replace('<BASE>', json.dumps(b)[1:-1]))
            code, brut = appeler(qui, route, demande)
            r[qui] = (code, neutre(json.loads(brut), b))
        # Une demande valable doit reussir des deux cotes : deux echecs semblables ne prouvent rien.
        egal = r['python'][0] == r['rust'][0] >= 400 if codes_seuls else r['python'] == r['rust'] and r['rust'][0] == 200 and r['rust'][1]['success'] == reussit
        verdict(nom, egal, r)
        return r['rust'][1]

    # --- lecture et import
    if scans:
        c = connexion(bases['python']); cur = c.cursor()
        cur.execute("SELECT Scan FROM DATA WHERE Scan IS NOT NULL")
        voulus = {os.path.basename(l[0].strip('#').replace('\\', '/')): l[0].strip('#')[2:] for l in cur.fetchall()}
        c.close()
        for nom in os.listdir(scans):
            if nom in voulus:
                for b in bases.values():
                    cible = os.path.join(os.path.dirname(b), voulus[nom]); os.makedirs(os.path.dirname(cible), exist_ok=True)
                    shutil.copy(os.path.join(scans, nom), cible)
    for nom, mois in (('import de deux mois avec scans', ['2026-09', '2026-12']), ('import complet', [])):
        for qui in PORTS: recus[qui].clear()
        t = {}
        for qui, b in bases.items():
            debut = time.time()
            appeler(qui, '/import', {'files': [{'path': b, 'nom': NOM}], 'employe_surnom': 'ESSAI', 'import_scans': bool(mois), 'selected_months': mois, 'job_id': 'j' + str(len(mois))})
            t[qui] = round(time.time() - debut, 1)
        print('     durees', t)
        etats = {qui: neutre(json.loads(appeler(qui, '/import-status/j' + str(len(mois)))[1]), b) for qui, b in bases.items()}
        # L'agent emet deux fois l'evenement final.
        suite = {q: [e['type'] for i, e in enumerate(x['events']) if not (e['type'] == 'done' and x['events'][i - 1]['type'] == 'done')] for q, x in etats.items()}
        verdict(nom + ' : evenements', suite['python'] == suite['rust'], suite)
        def lisible(envois, b):
            lus = []
            for chemin, champs, fichiers in envois:
                d = {k: json.loads(v) if k in ('data_rows', 'soldes_rows', 'all_entry_keys', 'scans_metadata') else v for k, v in champs.items()}
                lus.append((chemin, neutre(d, b), {k: v[:2] for k, v in fichiers.items()}))
            return lus
        lp, lr = lisible(recus['python'], bases['python']), lisible(recus['rust'], bases['rust'])
        ecart = next((i for i, (a, b) in enumerate(zip(lp, lr)) if a != b), None)
        detail = ''
        if ecart is not None:
            a, b = lp[ecart][1], lr[ecart][1]
            detail = [(k, str(a.get(k))[:300], str(b.get(k))[:300]) for k in {*a, *b} if a.get(k) != b.get(k)] or (lp[ecart][2], lr[ecart][2])
            if a.get('data_rows') != b.get('data_rows'):
                detail = next((x, y) for x, y in zip(a['data_rows'], b['data_rows']) if x != y)
        verdict(f'{nom} : {len(lp)} envois identiques', lp == lr, detail or (len(lp), len(lr)))
        pdf = {q: [(f[0], f[2]) for _, _, fs in recus[q] for f in fs.values()] for q in PORTS}
        if pdf['rust']:
            # Processus separe : PyMuPDF plante quand le pilote Access est charge dans le meme.
            dossier = os.path.join(os.path.dirname(os.path.dirname(bases['rust'])), 'pdf')
            os.makedirs(dossier, exist_ok=True)
            for q in PORTS:
                for i, (_, octets) in enumerate(pdf[q]):
                    with open(os.path.join(dossier, f'{i}.{q}.pdf'), 'wb') as f: f.write(octets)
            rendu = subprocess.run([sys.executable, os.path.join(ICI, 'comparer_pdf.py'), dossier], capture_output=True, text=True, encoding='utf-8')
            print(rendu.stdout, end='')
            ok = len(pdf['python']) == len(pdf['rust']) and rendu.returncode == 0
            if not ok: print(rendu.stderr[-800:])
            verdict(f'{len(pdf["rust"])} scans envoyes, images equivalentes', ok)

    # --- modification d'une ligne
    c = connexion(bases['python']); cur = c.cursor()
    un = lambda sql: cur.execute(sql).fetchone()[0]
    libre = un("SELECT TOP 1 ID FROM DATA WHERE Match IS NULL AND (Validation IS NULL OR Validation NOT IN ('1.RP','2.RAF')) ORDER BY ID DESC")
    pointee = un('SELECT TOP 1 ID FROM DATA WHERE Match IS NOT NULL ORDER BY ID DESC')
    validee = un("SELECT TOP 1 ID FROM DATA WHERE Validation = '2.RAF' AND Match IS NULL ORDER BY ID DESC")
    maj = lambda i, u: {'file_path': '<BASE>', 'id_access': i, 'updates': u}
    deux('modifier textes, date, Rec, montants', '/update-entry-access', maj(libre, {'Description': "Été d'essai « é »", 'Info': '', 'Detail': None, 'DateM': '2026-12-01', 'Rec': '22.019999', 'In': '1500.456', 'Out': '', 'BankRec': '2027-01-15'}))
    deux('BankRec efface', '/update-entry-access', maj(libre, {'BankRec': ''}))
    deux('champ interdit seul', '/update-entry-access', maj(libre, {'Match': 5}), True)
    deux('montant invalide', '/update-entry-access', maj(libre, {'In': 'abc'}), True)
    deux('montant fige : ligne pointee', '/update-entry-access', maj(pointee, {'In': 1}), True)
    deux('montant fige : ligne validee', '/update-entry-access', maj(validee, {'Out': 1}), True)
    deux('libelle modifiable sur ligne validee', '/update-entry-access', maj(validee, {'Description': 'Libelle corrige'}))
    deux('fichier absent', '/update-entry-access', {'file_path': 'C:/absent.accde', 'id_access': 1, 'updates': {'Info': 'x'}}, True)

    # --- pointage des tiers
    cur.execute("SELECT ID, PERS, [In], [Out], Cat, Journal FROM DATA WHERE Match IS NULL AND Cat LIKE '%00PERS%' AND PERS IS NOT NULL ORDER BY ID")
    par = {}
    for i, p, e, s, cat, j in cur.fetchall(): par.setdefault(' '.join(p.split()).upper(), []).append((i, round((s or 0) - (e or 0), 2)))
    paire = next(((a[0], b[0]) for l in par.values() for n, a in enumerate(l) for b in l[n + 1:] if a[1] and a[1] == -b[1]), None)
    tiers_libre = next(iter(par))
    if paire is None:  # aucune paire libre : on en cree une, a l'identique dans les deux copies
        for b in bases.values():
            k = connexion(b); q = k.cursor()
            for e, s in ((0, 700), (700, 0)): q.execute("INSERT INTO DATA (Journal, Cat, PERS, [In], [Out], Description) VALUES ('CFAN','00PERS',?,?,?,'essai pointage')", (tiers_libre, float(e), float(s)))
            k.commit(); k.close()
        c.close(); time.sleep(1); c = connexion(bases['python']); cur = c.cursor()
        paire = tuple(l[0] for l in cur.execute("SELECT ID FROM DATA WHERE Description = 'essai pointage' ORDER BY ID").fetchall())
    autre = next(l[0][0] for p, l in par.items() if p != tiers_libre and l[0][0] not in paire)
    c.close()
    tiers = lambda ids, m: {'file_path': '<BASE>', 'ids': ids, 'match': m}
    deux('pointage refuse : une seule ligne', '/pointage-tiers', tiers([paire[0]], paire[0]), True)
    deux('pointage refuse : Match hors selection', '/pointage-tiers', tiers(list(paire), 1), True)
    deux('pointage refuse : deux tiers ou total non nul', '/pointage-tiers', tiers([paire[0], autre], autre), True)
    deux('pointage', '/pointage-tiers', tiers([paire[1], paire[0]], paire[1]))
    deux('pointage refuse : deja pointe', '/pointage-tiers', tiers(list(paire), paire[0]), True)
    verdict('bases identiques apres pointage', contenu(bases['python']) == contenu(bases['rust']))
    deux('depointage', '/depointage-tiers', {'file_path': '<BASE>', 'match': paire[1]})
    deux('depointage refuse : rien a depointer', '/depointage-tiers', {'file_path': '<BASE>', 'match': paire[1]}, True)

    # --- soldes reels
    solde = lambda j, m, v, d=None: {'file_path': '<BASE>', 'journal': j, 'mois': m, 'montant': v, 'description': d}
    deux('solde reel cree', '/solde-reel', solde('CFAN', '2029-12', '1234567.891', 'comptage'))
    deux('solde reel mis a jour', '/solde-reel', solde('CFAN', '2029-12-05', 1000))
    deux('solde reel negatif, fevrier bissextile', '/solde-reel', solde('CFAN', '2028-02', '-50.5', ''))
    deux('solde reel refuse : journal vide', '/solde-reel', solde('', '2026-12', 1), True)
    deux('solde reel refuse : mois invalide', '/solde-reel', solde('X', '1999-12', 1), True)

    # --- export des transactions temporaires
    t = lambda n, **k: {'transaction_id': n, 'journal': 'CVTN', 'compte': '606100', 'description': f'Essai {n}', 'montant_out': 2500.5, 'montant_in': 0, 'date_rec': '2026-12-20', 'activ': 'EHAVAVSKJ', 'fin': 'FAN', **k}
    deux('export de sept lignes', '/export-access', {'file_path': '<BASE>', 'transactions': [
        t(1), t(2, fournisseur='904'), t(3, fournisseur_code='987654', fournisseur='987654', fournisseur_nom="Épicerie d'essai", fournisseur_ville='Vavatenina', fournisseur_adresse='Marché'),
        t(4, fournisseur='987654', fournisseur_nom='x'), t(5, date_rec='2027-03-31', pers='MICKI', detail='d', info='i'),
        t(6, montant_in='150000', montant_out=None), t(7, date_rec='2027-03-02', scan=None)]})
    deux('export : tiers inconnu sans nom', '/export-access', {'file_path': '<BASE>', 'transactions': [t(8, fournisseur='876543')]}, reussit=False)
    a, b = contenu(bases['python']), contenu(bases['rust'])
    for table in a:
        verdict(f'table {table} identique ({len(b[table])} lignes)', a[table] == b[table], [list(a[table] - b[table])[:2], list(b[table] - a[table])[:2]])

    # --- securite et compta avant 2025
    verdict('ecriture refusee depuis un autre site', appeler('rust', '/update-entry-access', maj(1, {'Info': 'x'}), 'https://pirate.com')[0] == 403)
    verdict('programme jamais ouvert', appeler('rust', '/open-file', {'file_path': 'C:/Windows/System32/calc.exe'})[0] == 403)
    if classeur:
        import openpyxl
        nom = os.path.basename(classeur)
        verdict('liste des classeurs', json.loads(appeler('python', '/historique-files')[1]) == json.loads(appeler('rust', '/historique-files')[1]))
        verdict('classeur telecharge', appeler('rust', '/historique-file?name=' + urllib.request.quote(nom))[1] == open(classeur, 'rb').read())
        modif = {'fichier': nom, 'ligne_source': 5, 'updates': {'libelle': 'Libellé <corrigé> & relu', 'numero_ouvrage': '12', 'numero_pdo': None}}
        r = deux('correction du classeur', '/historique-edit', modif)
        deux('classeur : ligne invalide', '/historique-edit', {**modif, 'ligne_source': 1}, True)
        lus = {}
        for q in PORTS:
            wb = openpyxl.load_workbook(os.path.join(histo[q], nom), read_only=True)
            f = 'GrandJournal' if 'GrandJournal' in wb.sheetnames else 'Saisie compta'
            lus[q] = [[x.value for x in l] for l in wb[f].iter_rows(min_row=1, max_row=8)]; wb.close()
        verdict('classeurs identiques apres correction', lus['python'] == lus['rust'], lus)
        print('     ligne 5 :', [x for x in lus['rust'][4] if x is not None][:12])


if __name__ == '__main__':
    main()
