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

export function beginAuthorization() {
  const back = location.origin + location.pathname;
  location.href = `${server()}/auth/garmin/start?return=${encodeURIComponent(back)}`;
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

export const requestHistory = (days) => send('/api/backfill', { method: 'POST', body: JSON.stringify({ days }) });

/** Disconnects: the server deregisters at Garmin and deletes everything it stored. */
export function signOut() {
  const current = token();
  prefs.set('garminToken', null);
  prefs.set('garminCursor', null);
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
