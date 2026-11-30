// net/ApiClient.js — fetch wrapper for the Hydria Quest 3D APIs (spec §13.7, §14.4). Three-free.
// CSRF header from the bootstrap (fallback: csrftoken cookie), 10 s timeout, one retry on network errors,
// 429 handling with retry_after_s (max 2 waits), and the single pending-result slot in storage 'pending'.
import { storage } from 'a3d/core/storage.js';

const TIMEOUT_MS = 10000;
const MAX_429_RETRIES = 2;
const PENDING_KEY = 'pending';

function readCookie(name) {
  try {
    const parts = String(globalThis.document ? document.cookie : '').split(';');
    for (const part of parts) {
      const i = part.indexOf('=');
      if (i < 0) continue;
      if (part.slice(0, i).trim() === name) return decodeURIComponent(part.slice(i + 1).trim());
    }
  } catch (_) { /* ignore */ }
  return '';
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Network-level failure (offline, DNS, timeout, aborted). */
class NetworkError extends Error {}

export class ApiClient {
  /**
   * @param {{urls:{questions:string, answer:string, result:string}, csrf?:string,
   *          onSessionExpired?:(info:{status:number, error:string})=>void}} opts
   */
  constructor({ urls, csrf = '', onSessionExpired = null } = {}) {
    this.urls = urls || {};
    this.csrf = csrf || '';
    this.onSessionExpired = typeof onSessionExpired === 'function' ? onSessionExpired : null;
  }

  _csrfToken() {
    return this.csrf || readCookie('csrftoken');
  }

  /** One HTTP exchange with timeout. Resolves {status, data, redirected}; rejects NetworkError. */
  async _fetchOnce(url, { method = 'GET', body = null } = {}) {
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), TIMEOUT_MS) : 0;
    const headers = { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' };
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      const token = this._csrfToken();
      if (token) headers['X-CSRFToken'] = token;
    }
    let res;
    try {
      res = await fetch(url, {
        method,
        headers,
        credentials: 'same-origin',
        cache: 'no-store',
        body: body === null ? undefined : JSON.stringify(body),
        signal: ctrl ? ctrl.signal : undefined,
      });
    } catch (e) {
      throw new NetworkError(e && e.message ? e.message : 'network');
    } finally {
      if (timer) clearTimeout(timer);
    }
    let data = null;
    try {
      const type = res.headers.get('content-type') || '';
      if (type.includes('json')) data = await res.json();
      else await res.text();
    } catch (_) { data = null; }
    return { status: res.status, data, redirected: !!res.redirected };
  }

  /**
   * Request with the retry policy: one retry on a network error, up to 2 waits on 429.
   * Returns {status, data, redirected} or {offline:true}.
   */
  async _request(url, opts = {}, onWait = null) {
    let netRetries = 1;
    let waits = MAX_429_RETRIES;
    for (;;) {
      let r;
      try {
        r = await this._fetchOnce(url, opts);
      } catch (e) {
        if (!(e instanceof NetworkError)) throw e;
        if (netRetries-- > 0) { await sleep(600); continue; }
        return { offline: true };
      }
      if (r.status === 429 && waits > 0) {
        const s = Math.max(1, Math.min(30, Number(r.data && r.data.retry_after_s) || 2));
        waits--;
        if (onWait) { try { onWait(s); } catch (_) { /* ignore */ } }
        await sleep(s * 1000 + 250);
        continue;
      }
      return r;
    }
  }

  /** Converts a raw response into the documented result shapes. */
  _shape(r) {
    if (r.offline) return { ok: false, offline: true };
    const { status, data, redirected } = r;
    if (redirected && (!data || typeof data !== 'object')) {
      // The login page answered instead of the API: the session is gone.
      return { ok: false, error: 'session', status, sessionExpired: true };
    }
    if (status >= 200 && status < 300 && data && data.ok !== false) return data;
    const error = (data && data.error) || (status >= 500 ? 'serveur' : 'reponse_invalide');
    const out = { ok: false, error, status };
    if (data && data.retry_after_s !== undefined) out.retry_after_s = data.retry_after_s;
    if (status === 403 && error === 'csrf') out.sessionExpired = true;
    return out;
  }

  _notifyExpired(res) {
    if (res && res.sessionExpired && this.onSessionExpired) {
      try { this.onSessionExpired({ status: res.status, error: res.error }); } catch (_) { /* ignore */ }
    }
  }

  /**
   * GET questions (creates the server GameRun).
   * @returns {Promise<{ok:true, run_id:string, level:number, questions:Array, best:object|null}
   *   | {ok:false, offline:true} | {ok:false, error:string, status:number}>}
   */
  async startRun(level, { count = null, onWait = null } = {}) {
    let url = `${this.urls.questions}?level=${encodeURIComponent(level)}`;
    if (count !== null && count !== undefined) url += `&count=${encodeURIComponent(count)}`;
    const res = this._shape(await this._request(url, { method: 'GET' }, onWait));
    this._notifyExpired(res);
    return res;
  }

  /** POST one answer; the server grades it. */
  async answer(runId, slot, choiceId) {
    const res = this._shape(await this._request(this.urls.answer, {
      method: 'POST', body: { run_id: runId, slot, choice_id: choiceId },
    }));
    this._notifyExpired(res);
    return res;
  }

  /**
   * POST the ResultPayload. On a network failure (or an expired CSRF session) the payload goes to the single
   * pending slot, unless storePending is false (abandons never overwrite a finished run waiting to be sent).
   */
  async submitResult(payload, { storePending = true } = {}) {
    const res = this._shape(await this._request(this.urls.result, { method: 'POST', body: payload }));
    if (storePending && (res.offline || (res.status === 403 && res.error === 'csrf') || res.error === 'session')) {
      this.storePending(payload);
      res.pendingStored = true;
    }
    this._notifyExpired(res);
    return res;
  }

  storePending(payload) {
    if (payload && payload.run_id) storage.set(PENDING_KEY, payload);
  }

  getPending() {
    const p = storage.get(PENDING_KEY, null);
    return p && typeof p === 'object' && p.run_id ? p : null;
  }

  /**
   * Boot-time flush of the pending slot: POST, then remove on any 2xx / 4xx (the server is idempotent).
   * Resolves {flushed:boolean, response?:object, payload?:object} (never rejects).
   */
  async flushPending() {
    const payload = this.getPending();
    if (!payload) return { flushed: false };
    try {
      const r = await this._request(this.urls.result, { method: 'POST', body: payload });
      if (r.offline) return { flushed: false, payload };
      if (r.redirected && (!r.data || typeof r.data !== 'object')) return { flushed: false, payload };
      if (r.status === 403 && r.data && r.data.error === 'csrf') return { flushed: false, payload };
      if (r.status >= 200 && r.status < 500) {
        storage.remove(PENDING_KEY);
        return { flushed: true, payload, response: this._shape(r) };
      }
    } catch (e) {
      console.warn('[a3d] envoi de la partie en attente', e);
    }
    return { flushed: false, payload };
  }
}
