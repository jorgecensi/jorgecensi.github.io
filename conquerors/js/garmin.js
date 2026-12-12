// Garmin Connect, through the Conquerors Garmin server (a Cloudflare Worker, source in the
// jorgecensi/conquerors-garmin repo). Garmin only delivers activities to a server,
// so the browser keeps just a session token for that server; Garmin keys never reach the app.
import { prefs } from './store.js';

// URL of the deployed Worker. Empty = the welcome screen shows "Garmin · coming soon".
const GARMIN_SERVER = 'https://conquerors-garmin.jorgecensi.workers.dev';

export class GarminError extends Error {
  constructor(message, kind = 'error') {
    super(message);
    this.kind = kind;
  }
}

const server = () => (prefs.get('garminServer') || GARMIN_SERVER).replace(/\/+$/, '');
export const available = () => Boolean(server());
export const token = () => prefs.get('garminToken');

const HANDOFF_TTL = 15 * 60 * 1000; // the server keeps a pending login this long

/** Running from the Home Screen rather than a browser tab. */
const installed = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;

const base64url = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

export async function beginAuthorization() {
  const back = location.origin + location.pathname;
  let url = `${server()}/auth/garmin/start?return=${encodeURIComponent(back)}`;
  if (installed()) {
    // The installed app may see Garmin's sign-in open in another browser (iOS uses the default browser),
    // so the redirect back would land there, not here. Instead the server parks the new session, and
    // this app collects it with a secret that never leaves the device; the server only sees its hash.
    const secret = base64url(crypto.getRandomValues(new Uint8Array(32)));
    const hash = base64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret))));
    prefs.set('garminHandoff', { secret, at: Date.now() });
    url += `&handoff=${hash}`;
  }
  location.href = url;
}

/** A login started from the installed app that hasn't been collected yet. */
export function pendingHandoff() {
  const pending = prefs.get('garminHandoff');
  if (pending && Date.now() - pending.at < HANDOFF_TTL) return pending;
  if (pending) prefs.set('garminHandoff', null);
  return null;
}

/**
 * Asks the server whether the pending installed-app login has finished.
 * Returns 'connected', 'pending' or 'none'; throws a GarminError if the login failed.
 */
export async function collectHandoff() {
  const pending = pendingHandoff();
  if (!pending) return 'none';
  let response;
  try {
    response = await fetch(`${server()}/auth/garmin/handoff`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ secret: pending.secret }),
    });
  } catch {
    return 'pending'; // offline for a moment: try again later
  }
  if (response.status === 202 || !response.ok) return 'pending';
  const result = await response.json();
  prefs.set('garminHandoff', null);
  if (!result.token) throw new GarminError(result.error === 'denied' ? 'Garmin access was denied.' : "Couldn't connect to Garmin. Please try again.");
  prefs.set('garminToken', result.token);
  prefs.set('garminCursor', null);
  return 'connected';
}

/** Handles the redirect back from the server (token in the URL fragment). Returns true if a login completed. */
export function completeAuthorization() {
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has('garmin') && !params.has('garmin_error')) return false;
  history.replaceState(null, '', location.pathname + location.search);
  const error = params.get('garmin_error');
  if (error) throw new GarminError(error === 'denied' ? 'Garmin access was denied.' : "Couldn't connect to Garmin. Please try again.");
  prefs.set('garminToken', params.get('garmin'));
  prefs.set('garminCursor', null);
  return true;
}

/** Activities the server received after `cursor`. Returns { activities, cursor, hasMore }. */
export function activitiesSince(cursor) {
  const query = cursor ? `?since=${encodeURIComponent(cursor)}` : '';
  return send(`/api/activities${query}`);
}

/** Disconnects: the server deregisters at Garmin and deletes everything it stored. */
export function signOut() {
  const current = token();
  prefs.set('garminToken', null);
  prefs.set('garminCursor', null);
  prefs.set('garminHandoff', null);
  if (current) {
    fetch(`${server()}/api/me`, { method: 'DELETE', headers: { Authorization: `Bearer ${current}` } }).catch(() => {});
  }
}

async function send(path, options = {}) {
  let response;
  try {
    response = await fetch(server() + path, {
      ...options,
      headers: { Authorization: `Bearer ${token()}`, ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
    });
  } catch {
    throw new GarminError("Couldn't reach the Garmin server. Check your connection and try again.");
  }
  if (response.status === 401) throw new GarminError('Your Garmin connection ended. Please connect again.', 'unauthorized');
  if (!response.ok) throw new GarminError(`The Garmin server returned an error (HTTP ${response.status}).`);
  return response.json();
}
