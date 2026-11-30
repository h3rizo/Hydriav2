// Client des points d'accès du mode Gestionnaire (spec §8.5). Réutilise net/ApiClient.js (CSRF, délai, nouvel essai, 429)
// avec un emplacement de résultat en attente séparé ('mgr_pending') et une copie de secours locale de la carrière.
import { ApiClient } from 'a3d/net/ApiClient.js';
import { storage } from 'a3d/core/storage.js';

const PENDING_KEY = 'mgr_pending';
const CAREER_BACKUP_KEY = 'mgr_career_backup';

export class ManagerApi extends ApiClient {
  /** urls : bootstrap.manager.urls {start, result, career, career_save, career_month, career_reset}. */
  constructor({ urls, csrf = '', onSessionExpired = null } = {}) {
    super({ urls, csrf, onSessionExpired });
  }

  async _call(url, opts, onWait = null) {
    const res = this._shape(await this._request(url, opts, onWait));
    this._notifyExpired(res);
    return res;
  }

  /** POST partie/ : {ok, run_id, seed, scenario, map:{code,url}, best} ou {ok:false, offline|error}. */
  startScenario(scenario, onWait = null) {
    return this._call(this.urls.start, { method: 'POST', body: { scenario } }, onWait);
  }

  /** POST resultat/ ; hors ligne (ou session expirée) : la charge utile va dans l'emplacement en attente. */
  async submitResult(payload, { storePending = true } = {}) {
    const res = await this._call(this.urls.result, { method: 'POST', body: payload });
    if (storePending && (res.offline || res.error === 'session' || (res.status === 403 && res.error === 'csrf'))) {
      this.storePending(payload);
      res.pendingStored = true;
    }
    return res;
  }

  storePending(payload) { if (payload && payload.run_id) storage.set(PENDING_KEY, payload); }

  getPending() {
    const p = storage.get(PENDING_KEY, null);
    return p && typeof p === 'object' && p.run_id ? p : null;
  }

  /** Envoi au démarrage du résultat en attente ; retiré sur toute réponse 2xx / 4xx (le serveur est idempotent). */
  async flushPending() {
    const payload = this.getPending();
    if (!payload) return { flushed: false };
    try {
      const r = await this._request(this.urls.result, { method: 'POST', body: payload });
      if (r.offline || (r.redirected && (!r.data || typeof r.data !== 'object'))) return { flushed: false, payload };
      if (r.status === 403 && r.data && r.data.error === 'csrf') return { flushed: false, payload };
      if (r.status >= 200 && r.status < 500) {
        storage.remove(PENDING_KEY);
        return { flushed: true, payload, response: this._shape(r) };
      }
    } catch (e) {
      console.warn('[a3d] envoi de la partie Gestionnaire en attente', e);
    }
    return { flushed: false, payload };
  }

  // ------------------------------------------------------------------ carrière
  loadCareer() { return this._call(this.urls.career, { method: 'GET' }); }

  saveCareer(state, revision, summary) {
    return this._call(this.urls.career_save, { method: 'POST', body: { state, revision, summary } });
  }

  closeMonth({ monthIndex, kpis, state, revision, summary }, onWait = null) {
    return this._call(this.urls.career_month, {
      method: 'POST', body: { month_index: monthIndex, kpis, state, revision, summary },
    }, onWait);
  }

  resetCareer() { return this._call(this.urls.career_reset, { method: 'POST', body: { confirm: true } }); }

  /** Copie de secours locale (dernier état connu), utilisée si le serveur est injoignable. */
  backupCareer(data) {
    try { storage.set(CAREER_BACKUP_KEY, { ...data, savedAt: Date.now() }); } catch (_) { /* stockage plein ou indisponible */ }
  }

  getCareerBackup() {
    const b = storage.get(CAREER_BACKUP_KEY, null);
    return b && typeof b === 'object' && b.state ? b : null;
  }

  clearCareerBackup() { storage.remove(CAREER_BACKUP_KEY); }
}
