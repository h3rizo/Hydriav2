# -*- coding: utf-8 -*-
"""Essaie la fenetre d'Hydria Compta (version de developpement) avec un faux serveur, un profil jetable et une copie de base.

    python essai_appli.py <copie.accde> <hydria-compta.exe> <dossier de travail> <dossier des scans> <AAAA-MM>
"""
import ctypes, glob, json, os, shutil, subprocess, sys, threading, time
from ctypes import wintypes
from http.server import ThreadingHTTPServer

from playwright.sync_api import sync_playwright

import comparer_agent as commun

PORT_MOTEUR, PORT_CDP = 8773, 9333
SITE = f'http://127.0.0.1:{commun.PORT_SERVEUR}'
cookies, travail_base, contexte_ouvert = [], {}, []
u32 = ctypes.windll.user32
u32.GetMenu.restype = u32.GetSubMenu.restype = wintypes.HMENU
u32.GetMenu.argtypes = [wintypes.HWND]; u32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
u32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
u32.GetMenuItemCount.argtypes = [wintypes.HMENU]
u32.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


class Site(commun.FauxHydria):
    def do_GET(self):
        connecte = 'sessionid=' in (self.headers.get('Cookie') or '')
        code, nature, corps = 200, 'text/html; charset=utf-8', f'<title>{self.path}</title><h1>Page {self.path}</h1>'
        if self.path == '/api/bases-diamex/':
            nature = 'application/json'
            code = 200 if connecte else 401
            corps = json.dumps({'fichiers': [{'path': travail_base['base'], 'nom': os.path.basename(travail_base['base'])}, {'path': 'C:/absente.accde', 'nom': 'absente.accde'}]} if connecte else {'success': False})
        octets = corps.encode()
        self.send_response(code); self.send_header('Content-Type', nature); self.send_header('Content-Length', str(len(octets))); self.end_headers(); self.wfile.write(octets)

    def do_POST(self):
        cookies.append(self.headers.get('Cookie') or '')
        super().do_POST()


def fenetres(pid):
    trouvees = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visiter(h, _):
        p = wintypes.DWORD(); u32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u32.IsWindowVisible(h): trouvees.append(h)
        return True
    u32.EnumWindows(visiter, 0)
    return trouvees


def menu(pid, voulu):
    """Choisit une entree du menu natif par son libelle."""
    for h in fenetres(pid):
        barre = u32.GetMenu(h)
        for i in range(max(0, u32.GetMenuItemCount(barre)) if barre else 0):
            sous = u32.GetSubMenu(barre, i)
            for j in range(u32.GetMenuItemCount(sous)):
                t = ctypes.create_unicode_buffer(200); u32.GetMenuStringW(sous, j, t, 200, 0x400)
                if t.value == voulu:
                    u32.PostMessageW(h, 0x111, u32.GetMenuItemID(sous, j), 0)
                    return True
    return False


def attendre(condition, delai=30):
    fin = time.time() + delai
    while time.time() < fin:
        r = condition()
        if r: return r
        # Playwright ne met ses pages a jour que pendant ses propres attentes.
        pages = contexte_ouvert[0].pages if contexte_ouvert else []
        pages[0].wait_for_timeout(300) if pages else time.sleep(0.3)


def main():
    source, exe, travail, scans, mois = sys.argv[1:6]
    commun.RETENIR = True
    shutil.rmtree(travail, ignore_errors=True); os.makedirs(travail, exist_ok=True)
    base = os.path.normpath(shutil.copy(source, os.path.join(travail, commun.NOM)))
    travail_base['base'] = base
    c = commun.connexion(base)
    c.execute('UPDATE DATA SET Scan = NULL WHERE Year(DateM) = ? AND Month(DateM) = ? AND ID Mod 2 = 0', (int(mois[:4]), int(mois[5:])))
    c.commit(); c.close()
    threading.Thread(target=ThreadingHTTPServer(('127.0.0.1', commun.PORT_SERVEUR), Site).serve_forever, daemon=True).start()
    env = {**os.environ, 'HYDRIA_COMPTA_SERVEUR': SITE, 'HYDRIA_COMPTA_PORT': str(PORT_MOTEUR), 'WEBVIEW2_USER_DATA_FOLDER': os.path.join(travail, 'profil'),
           'WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS': f'--remote-debugging-port={PORT_CDP}'}
    appli = subprocess.Popen([exe], env=env, stdout=open(os.path.join(travail, 'appli.log'), 'w'), stderr=subprocess.STDOUT)
    try:
        with sync_playwright() as p:
            def relier():
                try: return p.chromium.connect_over_cdp(f'http://127.0.0.1:{PORT_CDP}')
                except Exception: return None
            nav = attendre(relier, 60)
            contexte = nav.contexts[0]
            contexte_ouvert.append(contexte)
            page = attendre(lambda: next((x for x in contexte.pages if x.url.startswith(SITE)), None))
            commun.verdict('la fenetre ouvre le site', page is not None, [x.url for x in contexte.pages])
            demander = lambda route, corps=None: page.evaluate('''async ([u, c]) => { const r = await fetch(u, c ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(c)} : {}); return [r.status, await r.json()]; }''', [f'http://127.0.0.1:{PORT_MOTEUR}{route}', corps])
            commun.verdict('la page joint le moteur integre', demander('/health')[1].get('programme') == 'Hydria Compta')
            importer = {'files': [{'path': base, 'nom': commun.NOM}], 'employe_surnom': 'ESSAI', 'selected_months': [mois]}
            r = demander('/import', importer)[1]
            commun.verdict('sans connexion : import refuse avec explication', 'Connectez-vous' in json.dumps(r, ensure_ascii=False), r)
            page.evaluate("document.cookie = 'sessionid=essai123; path=/'")
            r = demander('/import', importer)[1]
            commun.verdict('connecte : import reussi avec la session de la fenetre', r.get('success') is True and 'sessionid=essai123' in cookies[-1], (r, cookies[-1:]))
            refus = page.evaluate("window.__TAURI_INTERNALS__ ? window.__TAURI_INTERNALS__.invoke('bases').then(() => 'accepte', e => 'refuse : ' + e) : 'absent'")
            commun.verdict('une page du site ne peut pas appeler les commandes de l appli', refus != 'accepte', refus)

            page.evaluate("void window.open('/apercu/', '_blank')")
            def titres():
                t = ctypes.create_unicode_buffer(200)
                return [(u32.GetWindowTextW(h, t, 200), t.value)[1] for h in fenetres(appli.pid)]
            # Playwright ne liste pas cette fenetre : on la cherche par son titre.
            commun.verdict('nouvel onglet ouvert dans une fenetre', attendre(lambda: '/apercu/ - Hydria Compta' in titres(), 15), titres())
            # Playwright detourne le fichier vers son dossier temporaire : rien n'arrive dans Telechargements.
            with page.expect_download(timeout=15000) as recu:
                page.evaluate("() => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob(['a;b'])); a.download = 'hydria-essai-telechargement.csv'; a.click(); }")
            commun.verdict('export telecharge', recu.value.suggested_filename == 'hydria-essai-telechargement.csv')
            commun.verdict('menu : page Import', menu(appli.pid, 'Import DiameX') and attendre(lambda: page.url.endswith('/comptabilite/import/')), page.url)

            commun.verdict('menu : outils', menu(appli.pid, 'Ranger les scans...'))
            outils = attendre(lambda: next((x for x in contexte.pages if 'outils.html' in x.url), None))
            outils.wait_for_selector('#base option', state='attached')
            commun.verdict('bases du serveur presentes sur le PC', outils.eval_on_selector_all('#base option', 'o => o.map(x => x.textContent)') == [commun.NOM])
            outils.fill('#dossier', scans); outils.fill('#mois', mois)
            outils.click('#analyser')
            outils.wait_for_selector('#resultat:not([hidden]), #erreur:not([hidden])', timeout=60000)
            outils.screenshot(path=os.path.join(travail, 'analyse.png'))
            print('    ', ' | '.join(outils.inner_text('.comptes').split('\n')), outils.inner_text('#erreur'))
            outils.click('text=Ranger les scans >> nth=-1')
            outils.wait_for_selector('#resultat h2.bon, #resultat h2.doute, #erreur:not([hidden])', timeout=180000)
            outils.screenshot(path=os.path.join(travail, 'bilan.png'))
            commun.verdict('aucun texte parasite', 'null' not in outils.inner_text('main:not([hidden])') and 'undefined' not in outils.inner_text('main:not([hidden])'))
            commun.verdict('rangement termine', outils.inner_text('#resultat h2').startswith('Termin'), outils.inner_text('#resultat')[:600])
            outils.click('#analyser')
            outils.wait_for_selector('#suite', timeout=60000)
            commun.verdict('seconde verification : tout est fait', 'Tout est d' in outils.inner_text('#suite'), outils.inner_text('#resultat')[:400])
            outils.click('text=État du moteur')
            attendre(lambda: 'Session Hydria' in outils.inner_text('#etat'))
            outils.screenshot(path=os.path.join(travail, 'etat.png'))
            print('    ', outils.inner_text('#etat').replace('\n', ' '))
        contexte_ouvert.clear()
        commun.verdict('menu : quitter', menu(appli.pid, 'Quitter') and attendre(lambda: appli.poll() is not None, 15) is not None or appli.poll() == 0, appli.poll())
    finally:
        if appli.poll() is None: appli.terminate()
        for f in glob.glob(os.path.expanduser(f'~/Documents/Sauvegardes DiameX/{commun.NOM[:-6]}.*')): os.remove(f)
        time.sleep(2)
        for d in ('profil', 'EHA-Soakoja-Vavatenina.Scan'): shutil.rmtree(os.path.join(travail, d), ignore_errors=True)
    print(f'\n{len(commun.echecs)} ecart(s)')
    sys.exit(bool(commun.echecs))


if __name__ == '__main__':
    main()
