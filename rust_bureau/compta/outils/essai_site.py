# -*- coding: utf-8 -*-
"""Ouvre le vrai site dans la version de developpement, sans se connecter : la page de connexion doit joindre le moteur local.

    python essai_site.py <hydria-compta.exe> <dossier de travail>
"""
import os, shutil, subprocess, sys, time

from playwright.sync_api import sync_playwright

from essai_appli import PORT_CDP, PORT_MOTEUR, attendre, contexte_ouvert
import comparer_agent as commun


def main():
    exe, travail = sys.argv[1:3]
    os.makedirs(travail, exist_ok=True)
    env = {**os.environ, 'HYDRIA_COMPTA_PORT': str(PORT_MOTEUR), 'WEBVIEW2_USER_DATA_FOLDER': os.path.join(travail, 'profil-site'),
           'WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS': f'--remote-debugging-port={PORT_CDP}'}
    appli = subprocess.Popen([exe], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        with sync_playwright() as p:
            def relier():
                try: return p.chromium.connect_over_cdp(f'http://127.0.0.1:{PORT_CDP}')
                except Exception: return None
            contexte = attendre(relier, 60).contexts[0]
            contexte_ouvert.append(contexte)
            page = attendre(lambda: next((x for x in contexte.pages if x.url.startswith('https://compta.hydria.mg/')), None), 60)
            commun.verdict('compta.hydria.mg ouvert depuis la page de demarrage', page is not None, [x.url for x in contexte.pages])
            page.wait_for_load_state('load', timeout=60000)
            print('    ', page.url, '|', page.title())
            debut = time.time()
            r = page.evaluate(f"""() => Promise.race([fetch('http://127.0.0.1:{PORT_MOTEUR}/health').then(r => r.json()).then(j => j.programme + ' ' + j.version, e => 'echec : ' + e), new Promise(r => setTimeout(() => r('sans reponse : autorisation demandee ?'), 12000))])""")
            commun.verdict(f'le site HTTPS joint le moteur en {round(time.time() - debut, 1)} s, sans autorisation a donner', r.startswith('Hydria Compta'), r)
            r = page.evaluate(f"""() => fetch('http://127.0.0.1:{PORT_MOTEUR}/update-entry-access', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: '{{"file_path": "C:/absente.accde", "id_access": 1, "updates": {{"Info": "x"}}}}'}}).then(async r => r.status + ' ' + (await r.text()), e => 'echec : ' + e)""")
            commun.verdict('une demande du site arrive au moteur (base absente : refus clair)', r.startswith('404'), r)
            page.screenshot(path=os.path.join(travail, 'site.png'))
    finally:
        appli.terminate(); time.sleep(2)
        shutil.rmtree(os.path.join(travail, 'profil-site'), ignore_errors=True)
    sys.exit(bool(commun.echecs))


main()
