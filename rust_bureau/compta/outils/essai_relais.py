# -*- coding: utf-8 -*-
"""Un ancien agent occupe le port au demarrage : l'appli le dit, puis prend le relais quand il est ferme.

    python essai_relais.py <hydria-compta.exe> <dossier de travail>
"""
import json, os, shutil, subprocess, sys, time, urllib.request

PORT = 8774
AGENT = f'''
from http.server import BaseHTTPRequestHandler, HTTPServer
class A(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{{"ok": true, "version": "1.8"}}')
HTTPServer(('127.0.0.1', {PORT}), A).serve_forever()
'''


def sante():
    try: return json.loads(urllib.request.urlopen(f'http://127.0.0.1:{PORT}/health', timeout=3).read())
    except OSError: return {}


def main():
    exe, travail = sys.argv[1:3]
    profil = os.path.join(travail, 'profil-relais')
    agent = subprocess.Popen([sys.executable, '-c', AGENT]); time.sleep(2)
    appli = subprocess.Popen([exe], env={**os.environ, 'HYDRIA_COMPTA_PORT': str(PORT), 'WEBVIEW2_USER_DATA_FOLDER': profil})
    try:
        time.sleep(8)
        avant = sante()
        agent.terminate(); agent.wait(); debut = time.time()
        while time.time() - debut < 20 and sante().get('programme') != 'Hydria Compta': time.sleep(0.5)
        apres = sante()
        ok = avant.get('version') == '1.8' and apres.get('programme') == 'Hydria Compta'
        print('[OK]' if ok else '[ERROR]', f"relais pris en {time.time() - debut:.0f} s", avant, apres)
    finally:
        appli.terminate(); agent.poll() is None and agent.terminate(); time.sleep(2)
        shutil.rmtree(profil, ignore_errors=True)
    sys.exit(not ok)


main()
