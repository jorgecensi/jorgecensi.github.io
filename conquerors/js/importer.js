// Imports past activities from files: FIT, GPX and TCX, or a zip of them. That covers Garmin Connect's
// "Export Your Data" archive, whose activities sit in nested zips of FIT files. Everything is read in the
// browser; no file leaves the device.
import { distance, encodePolyline } from './geo.js';

export const ACCEPT = '.fit,.gpx,.tcx,.zip';

/**
 * Reads the given files and returns { activities, skipped }. Activities use the same shape as synced ones,
 * plus `source: 'file'`. `skipped` counts files that had no outdoor GPS route (indoor, swims, settings files…).
 * `onProgress(done)` is called as files are read.
 */
export async function importFiles(files, onProgress = () => {}) {
  const activities = [];
  let skipped = 0;
  let done = 0;
  const visit = async (name, blob) => {
    const lower = name.toLowerCase();
    if (lower.endsWith('.zip')) {
      for (const entry of await zipEntries(blob)) await visit(entry.name, await entry.read());
      return;
    }
    if (!/\.(fit|gpx|tcx)$/.test(lower)) return;
    let activity = null;
    try {
      if (lower.endsWith('.fit')) activity = parseFit(new DataView(await blob.arrayBuffer()));
      else if (lower.endsWith('.gpx')) activity = parseGpx(await blob.text());
      else activity = parseTcx(await blob.text());
    } catch { /* unreadable or not an activity: counted as skipped */ }
    if (activity) activities.push(activity);
    else skipped++;
    if (++done % 20 === 0) {
      onProgress(done);
      await new Promise((resolve) => setTimeout(resolve)); // keep the page responsive on big archives
    }
  };
  for (const file of files) await visit(file.name, file);
  onProgress(done);
  return { activities, skipped };
}

/** Synced activities win over imported ones that start within two minutes of them (the same workout). */
export function mergeImported(synced, imported) {
  const near = nearStart(synced);
  return synced.concat(imported.filter((a) => !near(a.startDate)));
}

/** Adds newly imported activities to earlier imports, dropping repeats of the same workout. Returns { list, added }. */
export function addImported(existing, incoming) {
  const nearExisting = nearStart(existing);
  const fresh = [];
  for (const a of [...incoming].sort((x, y) => x.startDate - y.startDate)) {
    const previous = fresh[fresh.length - 1];
    if (nearExisting(a.startDate) || (previous && a.startDate - previous.startDate <= 120000)) continue;
    fresh.push(a);
  }
  return { list: existing.concat(fresh).sort((x, y) => y.startDate - x.startDate), added: fresh.length };
}

/** Returns a test for "some activity in `activities` starts within two minutes of t". */
function nearStart(activities) {
  const starts = activities.map((a) => a.startDate).sort((a, b) => a - b);
  return (t) => {
    let lo = 0, hi = starts.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (starts[mid] < t - 120000) lo = mid + 1; else hi = mid; }
    return lo < starts.length && starts[lo] <= t + 120000;
  };
}

// ---------- Building an activity ----------

const SPORTS = { running: 'Run', cycling: 'Ride', walking: 'Walk', hiking: 'Hike', mountaineering: 'Hike', biking: 'Ride', e_biking: 'EBikeRide' };
// Old Strava GPX exports give the type as a number.
const STRAVA_TYPE_NUMBERS = { 1: 'Ride', 4: 'Hike', 9: 'Run', 10: 'Walk' };

function toActivity({ points, startDate, sportType, name, distance: meters, movingTime }) {
  const route = points.filter(([lat, lon]) => Number.isFinite(lat) && Number.isFinite(lon) && !(lat === 0 && lon === 0)
    && Math.abs(lat) <= 90 && Math.abs(lon) <= 180);
  if (route.length < 2 || !Number.isFinite(startDate)) return null;
  const thinned = thin(route);
  const measured = thinned.slice(1).reduce((sum, p, i) => sum + distance(thinned[i], p), 0);
  return {
    id: `file:${Math.round(startDate / 1000)}`,
    name: name || `${sportLabel(sportType)} · ${new Date(startDate).toLocaleDateString()}`,
    sportType,
    startDate,
    distance: meters > 0 ? meters : measured,
    movingTime: movingTime > 0 ? Math.round(movingTime) : 0,
    polyline: encodePolyline(thinned),
    source: 'file',
  };
}

const sportLabel = (type) => ({ Run: 'Run', TrailRun: 'Trail run', Ride: 'Ride', Walk: 'Walk', Hike: 'Hike' })[type] || type;
const titleCase = (s) => s.replace(/([a-z])([A-Z])/g, '$1 $2').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

/** Keeps a point once it is at least 15 m from the last kept one, like the Garmin server does. */
function thin(points, minMeters = 15) {
  if (points.length <= 2) return points;
  const kept = [points[0]];
  for (let i = 1; i < points.length - 1; i++) if (distance(kept[kept.length - 1], points[i]) >= minMeters) kept.push(points[i]);
  kept.push(points[points.length - 1]);
  return kept;
}

function sportFromName(raw) {
  const key = String(raw || '').trim().toLowerCase().replace(/[\s-]+/g, '_');
  if (/^\d+$/.test(key)) return STRAVA_TYPE_NUMBERS[key] || 'Workout';
  if (/treadmill|indoor|virtual|trainer|spin/.test(key)) return null;
  if (key.includes('trail')) return 'TrailRun';
  if (key.includes('mountain_bik') || key === 'mtb') return 'MountainBikeRide';
  if (key.includes('gravel')) return 'GravelRide';
  if (key.includes('run')) return 'Run';
  if (key.includes('walk')) return 'Walk';
  if (key.includes('hik')) return 'Hike';
  if (/cycl|bik|ride/.test(key)) return 'Ride';
  return SPORTS[key] || (key ? titleCase(key) : 'Workout');
}

// ---------- GPX and TCX ----------

function xml(text) {
  const doc = new DOMParser().parseFromString(text, 'application/xml');
  if (doc.getElementsByTagName('parsererror').length) throw new Error('bad xml');
  return doc;
}
const byTag = (node, tag) => [...node.getElementsByTagNameNS('*', tag)];
const firstText = (node, tag) => byTag(node, tag)[0]?.textContent.trim() || '';

function parseGpx(text) {
  const doc = xml(text);
  let pts = byTag(doc, 'trkpt');
  if (!pts.length) pts = byTag(doc, 'rtept');
  const points = pts.map((p) => [Number(p.getAttribute('lat')), Number(p.getAttribute('lon'))]);
  const times = pts.map((p) => Date.parse(firstText(p, 'time'))).filter(Number.isFinite);
  const trk = byTag(doc, 'trk')[0] || doc;
  const sportType = sportFromName(firstText(trk, 'type') || 'Workout');
  if (!sportType) return null;
  const startDate = times[0] ?? Date.parse(firstText(byTag(doc, 'metadata')[0] || doc, 'time'));
  const movingTime = times.length > 1 ? (times[times.length - 1] - times[0]) / 1000 : 0;
  return toActivity({ points, startDate, sportType, name: firstText(trk, 'name'), movingTime });
}

function parseTcx(text) {
  const doc = xml(text);
  const activity = byTag(doc, 'Activity')[0];
  if (!activity) return null;
  const sportType = sportFromName(activity.getAttribute('Sport') || 'Workout');
  if (!sportType) return null;
  const points = byTag(activity, 'Position').map((p) => [Number(firstText(p, 'LatitudeDegrees')), Number(firstText(p, 'LongitudeDegrees'))]);
  const laps = byTag(activity, 'Lap');
  const sum = (tag) => laps.reduce((s, lap) => s + (Number(lap.getElementsByTagNameNS('*', tag)[0]?.textContent) || 0), 0);
  const startDate = Date.parse(firstText(activity, 'Id')) || Date.parse(laps[0]?.getAttribute('StartTime'));
  return toActivity({ points, startDate, sportType, distance: sum('DistanceMeters'), movingTime: sum('TotalTimeSeconds') });
}

// ---------- FIT (Garmin's binary format) ----------

const FIT_EPOCH = 631065600000; // 1989-12-31T00:00:00Z
const SEMICIRCLE = 180 / 2 ** 31;
// FIT profile `sport` and `sub_sport` values that matter here (from Garmin's FIT SDK).
const FIT_SPORTS = { 1: 'Run', 2: 'Ride', 11: 'Walk', 16: 'Hike', 17: 'Hike', 21: 'EBikeRide', 65: 'Wheelchair', 66: 'Wheelchair' };
const FIT_SUB_SPORTS = { 3: 'TrailRun', 8: 'MountainBikeRide', 9: 'MountainBikeRide', 12: 'Handcycle', 46: 'GravelRide', 47: 'EMountainBikeRide', 127: 'EMountainBikeRide' };
const FIT_INDOOR_SUB_SPORTS = new Set([1, 5, 6, 14, 15, 16, 25, 26, 27, 45, 58, 68, 71, 86, 87, 88]);
const FIT_SPORT_NAMES = { 0: 'Workout', 5: 'Swim', 10: 'Workout', 12: 'Nordic Ski', 13: 'Alpine Ski', 14: 'Snowboard', 15: 'Rowing', 19: 'Paddling', 30: 'Inline Skate', 35: 'Snowshoe', 37: 'Stand Up Paddling', 38: 'Surfing', 41: 'Kayaking', 88: 'Canoeing' };

function parseFit(view) {
  const headerSize = view.getUint8(0);
  if (view.byteLength < 14 || String.fromCharCode(view.getUint8(8), view.getUint8(9), view.getUint8(10), view.getUint8(11)) !== '.FIT') return null;
  const end = Math.min(view.byteLength, headerSize + view.getUint32(4, true));
  const definitions = [];
  const points = [];
  let fileType = null, session = null, lastTimestamp = 0, firstTimestamp = 0;
  let pos = headerSize;

  while (pos < end) {
    const header = view.getUint8(pos++);
    if (header & 0x80) { // compressed timestamp header: a record message with a 5-bit time offset
      const def = definitions[(header >> 5) & 0x3];
      if (!def) return null;
      const offset = header & 0x1f;
      lastTimestamp += (offset - lastTimestamp) & 0x1f;
      const fields = readFields(view, pos, def);
      pos += def.size;
      if (def.global === 20) addRecord(fields, lastTimestamp);
      continue;
    }
    const local = header & 0x0f;
    if (header & 0x40) { // definition message
      const little = view.getUint8(pos + 1) === 0;
      const global = view.getUint16(pos + 2, little);
      const count = view.getUint8(pos + 4);
      pos += 5;
      const fields = [];
      let size = 0;
      for (let i = 0; i < count; i++, pos += 3) {
        const field = { num: view.getUint8(pos), size: view.getUint8(pos + 1), type: view.getUint8(pos + 2) & 0x1f, offset: size };
        fields.push(field);
        size += field.size;
      }
      if (header & 0x20) { // developer fields: skipped, but they take up space
        const devCount = view.getUint8(pos++);
        for (let i = 0; i < devCount; i++, pos += 3) size += view.getUint8(pos + 1);
      }
      definitions[local] = { global, little, fields, size };
      continue;
    }
    const def = definitions[local];
    if (!def) return null;
    const fields = readFields(view, pos, def);
    pos += def.size;
    if (fields[253] !== undefined) lastTimestamp = fields[253];
    if (def.global === 0) fileType = fields[0];
    else if (def.global === 20) addRecord(fields, lastTimestamp);
    else if (def.global === 18 && !session) session = fields;
  }

  function addRecord(fields, timestamp) {
    if (!firstTimestamp && timestamp) firstTimestamp = timestamp;
    const lat = fields[0], lon = fields[1];
    if (lat !== undefined && lon !== undefined) points.push([lat * SEMICIRCLE, lon * SEMICIRCLE]);
  }

  if (fileType !== 4) return null; // 4 = activity; skips settings, monitoring and course files
  const sport = session?.[5], subSport = session?.[6];
  if (FIT_INDOOR_SUB_SPORTS.has(subSport)) return null;
  const sportType = FIT_SUB_SPORTS[subSport] || FIT_SPORTS[sport] || FIT_SPORT_NAMES[sport] || 'Workout';
  const start = session?.[2] ?? firstTimestamp;
  return toActivity({
    points,
    startDate: start ? FIT_EPOCH + start * 1000 : NaN,
    sportType,
    distance: session?.[9] !== undefined ? session[9] / 100 : 0,
    movingTime: session?.[8] !== undefined ? session[8] / 1000 : 0,
  });
}

// Reads the fields we use (numbers only); invalid values come back undefined.
function readFields(view, pos, def) {
  const out = {};
  for (const f of def.fields) {
    const at = pos + f.offset;
    let value;
    switch (f.type) {
      case 0x00: case 0x02: case 0x0a: if (f.size === 1) value = nonInvalid(view.getUint8(at), 0xff, f.type === 0x0a ? 0 : -1); break;
      case 0x01: if (f.size === 1) value = nonInvalid(view.getInt8(at), 0x7f); break;
      case 0x03: if (f.size === 2) value = nonInvalid(view.getInt16(at, def.little), 0x7fff); break;
      case 0x04: case 0x0b: if (f.size === 2) value = nonInvalid(view.getUint16(at, def.little), 0xffff, f.type === 0x0b ? 0 : -1); break;
      case 0x05: if (f.size === 4) value = nonInvalid(view.getInt32(at, def.little), 0x7fffffff); break;
      case 0x06: case 0x0c: if (f.size === 4) value = nonInvalid(view.getUint32(at, def.little), 0xffffffff, f.type === 0x0c ? 0 : -1); break;
      default: break; // strings, floats, 64-bit and arrays: not needed
    }
    if (value !== undefined) out[f.num] = value;
  }
  return out;
}
const nonInvalid = (value, invalid, alsoInvalid = -1) => (value === invalid || value === alsoInvalid ? undefined : value);

// ---------- ZIP (no library: the browser inflates) ----------

async function zipEntries(blob) {
  const tailSize = Math.min(blob.size, 66000);
  const tail = new DataView(await blob.slice(blob.size - tailSize).arrayBuffer());
  let eocd = -1;
  for (let i = tail.byteLength - 22; i >= 0; i--) if (tail.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  if (eocd < 0) throw new Error('Not a zip file');
  let count = tail.getUint16(eocd + 10, true);
  let dirSize = tail.getUint32(eocd + 12, true);
  let dirOffset = tail.getUint32(eocd + 16, true);
  if (dirOffset === 0xffffffff || count === 0xffff) { // ZIP64: archives over 4 GB or with 65535+ files
    const locator = eocd - 20;
    if (locator < 0 || tail.getUint32(locator, true) !== 0x07064b50) throw new Error('Unsupported zip');
    const record = new DataView(await blob.slice(Number(tail.getBigUint64(locator + 8, true))).slice(0, 56).arrayBuffer());
    count = Number(record.getBigUint64(32, true));
    dirSize = Number(record.getBigUint64(40, true));
    dirOffset = Number(record.getBigUint64(48, true));
  }
  const dir = new DataView(await blob.slice(dirOffset, dirOffset + dirSize).arrayBuffer());
  const decoder = new TextDecoder();
  const entries = [];
  for (let p = 0, i = 0; i < count && p + 46 <= dir.byteLength; i++) {
    if (dir.getUint32(p, true) !== 0x02014b50) break;
    const method = dir.getUint16(p + 10, true);
    let compressed = dir.getUint32(p + 20, true);
    let local = dir.getUint32(p + 42, true);
    const nameLen = dir.getUint16(p + 28, true), extraLen = dir.getUint16(p + 30, true), commentLen = dir.getUint16(p + 32, true);
    const name = decoder.decode(new Uint8Array(dir.buffer, dir.byteOffset + p + 46, nameLen));
    if (compressed === 0xffffffff || local === 0xffffffff) { // sizes live in the ZIP64 extra field
      for (let e = p + 46 + nameLen; e < p + 46 + nameLen + extraLen;) {
        const id = dir.getUint16(e, true), len = dir.getUint16(e + 2, true);
        if (id === 0x0001) {
          let q = e + 4;
          if (dir.getUint32(p + 24, true) === 0xffffffff) q += 8; // uncompressed size, not needed
          if (compressed === 0xffffffff) { compressed = Number(dir.getBigUint64(q, true)); q += 8; }
          if (local === 0xffffffff) local = Number(dir.getBigUint64(q, true));
        }
        e += 4 + len;
      }
    }
    p += 46 + nameLen + extraLen + commentLen;
    if (name.endsWith('/') || (method !== 0 && method !== 8) || !/\.(fit|gpx|tcx|zip)$/i.test(name)) continue;
    entries.push({
      name,
      async read() {
        const header = new DataView(await blob.slice(local, local + 30).arrayBuffer());
        const start = local + 30 + header.getUint16(26, true) + header.getUint16(28, true);
        const data = blob.slice(start, start + compressed);
        if (method === 0) return data;
        return new Response(data.stream().pipeThrough(new DecompressionStream('deflate-raw'))).blob();
      },
    });
  }
  return entries;
}
