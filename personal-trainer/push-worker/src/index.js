// Personal Trainer reminders — a small Cloudflare Worker.
//
// The app (jorgecensi.com/personal-trainer/) is a static GitHub Pages site, so it
// can't send Web Push itself. When the user turns reminders on in Settings, the app
// posts its push subscription here with just what's needed to time a reminder:
// planned days and time, time zone, weekly goal and this week's count. Nothing
// about the workouts themselves is stored.
//
// A cron trigger (every 15 minutes) then sends:
//   - a reminder at the planned time on planned days (skipped if already trained
//     that day), and
//   - at most one gentle nudge a week, at 6 pm local on Thursday, Friday or Saturday,
//     when the sessions still to do are at least as many as the days left after today.
//
// Storage: one KV entry per subscription, keyed by a hash of its endpoint.

import { sendPush, b64urlDecode } from './webpush.js';

export const WINDOW_MIN = 30;            // a reminder may go out up to 30 min late
export const NUDGE_MIN = 18 * 60;        // 6 pm local
export const NUDGE_DAYS = [3, 4, 5];     // Thu, Fri, Sat (0 = Monday)
const MAX_BODY = 8 * 1024;
const TEST_COOLDOWN_MS = 60 * 1000;
const APP_URL = '/personal-trainer/';

// Only real browser push services, so this Worker can't be used to POST to
// arbitrary URLs.
const PUSH_HOSTS = [
    /^fcm\.googleapis\.com$/,
    /^updates\.push\.services\.mozilla\.com$/,
    /^push\.services\.mozilla\.com$/,
    /^web\.push\.apple\.com$/,
    /^[a-z0-9-]+\.notify\.windows\.com$/
];

// ---------- small helpers ----------

function json(data, status, cors) {
    return new Response(data === null ? null : JSON.stringify(data), {
        status: status || 200,
        headers: Object.assign({ 'Content-Type': 'application/json' }, cors)
    });
}

function corsHeaders(req, env) {
    const origin = req.headers.get('Origin') || '';
    const allowed = String(env.ALLOWED_ORIGINS || '').split(',').map((s) => s.trim()).filter(Boolean);
    if (!allowed.includes(origin)) return null;
    return {
        'Access-Control-Allow-Origin': origin,
        'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type',
        'Access-Control-Max-Age': '86400',
        Vary: 'Origin'
    };
}

async function keyFor(endpoint) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
    return 'sub:' + [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

function isDate(s) { return typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s); }

function validTimeZone(tz) {
    if (typeof tz !== 'string' || !tz || tz.length > 64) return false;
    try { new Intl.DateTimeFormat('en', { timeZone: tz }); return true; } catch (e) { return false; }
}

function validEndpoint(endpoint) {
    if (typeof endpoint !== 'string' || endpoint.length > 1024) return false;
    try {
        const u = new URL(endpoint);
        return u.protocol === 'https:' && PUSH_HOSTS.some((re) => re.test(u.hostname));
    } catch (e) { return false; }
}

function keyLength(b64) {
    try { return b64urlDecode(String(b64)).length; } catch (e) { return -1; }
}

// Returns a clean record or throws with a message.
export function parseSubscribe(body) {
    const sub = body && body.subscription;
    if (!sub || !validEndpoint(sub.endpoint)) throw new Error('subscription endpoint missing or not a known push service');
    const keys = sub.keys || {};
    if (keyLength(keys.p256dh) !== 65 || keyLength(keys.auth) !== 16) throw new Error('subscription keys missing');
    const plan = body.plan || {};
    const days = Array.isArray(plan.days) ? [...new Set(plan.days)] : null;
    if (!days || days.length > 7 || !days.every((d) => Number.isInteger(d) && d >= 0 && d <= 6)) throw new Error('plan.days must be 0-6');
    if (typeof plan.time !== 'string' || !/^([01]\d|2[0-3]):[0-5]\d$/.test(plan.time)) throw new Error('plan.time must be HH:MM');
    if (!validTimeZone(body.tz)) throw new Error('tz must be an IANA time zone');
    const goal = body.goal;
    if (!Number.isInteger(goal) || goal < 1 || goal > 7) throw new Error('goal must be 1-7');
    const done = body.done;
    if (!Number.isInteger(done) || done < 0 || done > 100) throw new Error('done must be 0-100');
    if (!isDate(body.week)) throw new Error('week must be YYYY-MM-DD');
    if (body.lastDay !== null && body.lastDay !== undefined && !isDate(body.lastDay)) throw new Error('lastDay must be YYYY-MM-DD');
    return {
        subscription: { endpoint: sub.endpoint, keys: { p256dh: keys.p256dh, auth: keys.auth } },
        plan: { days: days.sort((a, b) => a - b), time: plan.time },
        tz: body.tz,
        goal,
        done,
        week: body.week,
        lastDay: body.lastDay || null
    };
}

// The wall-clock date, weekday (0 = Monday) and minutes past midnight at `ts` in `tz`.
export function localParts(ts, tz) {
    const f = new Intl.DateTimeFormat('en-US', {
        timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', weekday: 'short', hourCycle: 'h23'
    });
    const p = {};
    for (const part of f.formatToParts(new Date(ts))) p[part.type] = part.value;
    return {
        date: `${p.year}-${p.month}-${p.day}`,
        weekday: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].indexOf(p.weekday),
        minutes: (Number(p.hour) % 24) * 60 + Number(p.minute)
    };
}

// The Monday (YYYY-MM-DD) of the week containing local date `date`.
export function mondayOf(date, weekday) {
    const d = new Date(`${date}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() - weekday);
    return d.toISOString().slice(0, 10);
}

function planMinutes(time) {
    const [h, m] = time.split(':').map(Number);
    return h * 60 + m;
}

// What, if anything, to send this record right now. Pure, so it can be tested.
export function decide(rec, now) {
    const lp = localParts(now, rec.tz);
    const week = mondayOf(lp.date, lp.weekday);
    const done = rec.week === week ? rec.done : 0;
    const goal = rec.goal;
    const left = Math.max(0, goal - done);
    const sent = rec.sent || {};
    const trainedToday = rec.lastDay === lp.date;
    const inWindow = (start) => lp.minutes >= start && lp.minutes < start + WINDOW_MIN;

    const planStart = planMinutes(rec.plan.time);
    if (rec.plan.days.includes(lp.weekday) && inWindow(planStart) && sent.plan !== lp.date && !trainedToday) {
        return {
            mark: { plan: lp.date },
            message: {
                title: 'Time for your workout',
                body: left > 0
                    ? `${done} of ${goal} this week. Tired? A 5-minute minimum day still counts.`
                    : 'Your goal for the week is already met, so this one is a bonus.',
                tag: 'pt-plan',
                url: APP_URL
            }
        };
    }

    const daysAfterToday = 6 - lp.weekday;
    if (NUDGE_DAYS.includes(lp.weekday) && inWindow(NUDGE_MIN) && sent.nudge !== week
        && sent.plan !== lp.date && !trainedToday && left > 0 && left >= daysAfterToday) {
        return {
            mark: { nudge: week },
            message: {
                title: `${done} of ${goal} this week`,
                body: `${left} to go and ${daysAfterToday === 0 ? 'today is the last day' : `${daysAfterToday + 1} days left`}. Even a 5-minute minimum day counts.`,
                tag: 'pt-nudge',
                url: APP_URL
            }
        };
    }
    return null;
}

function vapidFrom(env) {
    return { publicKey: env.VAPID_PUBLIC_KEY, privateKey: env.VAPID_PRIVATE_KEY, subject: env.VAPID_SUBJECT };
}

// One pass over every subscription. Exported for tests (pass `now` and a fake fetch).
export async function runCron(env, now, fetchImpl) {
    const vapid = vapidFrom(env);
    const result = { checked: 0, sent: 0, removed: 0, failed: 0 };
    let cursor;
    do {
        const page = await env.SUBS.list({ prefix: 'sub:', cursor });
        for (const k of page.keys) {
            result.checked += 1;
            const rec = await env.SUBS.get(k.name, 'json');
            if (!rec) continue;
            let todo;
            try { todo = decide(rec, now); } catch (e) { result.failed += 1; continue; }
            if (!todo) continue;
            let status;
            try {
                status = await sendPush(rec.subscription, todo.message, vapid, { fetchImpl });
            } catch (e) {
                result.failed += 1;
                continue;
            }
            if (status === 404 || status === 410) {
                await env.SUBS.delete(k.name);
                result.removed += 1;
            } else if (status >= 200 && status < 300) {
                rec.sent = Object.assign({}, rec.sent, todo.mark);
                await env.SUBS.put(k.name, JSON.stringify(rec));
                result.sent += 1;
            } else {
                // 429 or 5xx: leave it unmarked so the next run, still inside the
                // window, tries again.
                result.failed += 1;
            }
        }
        cursor = page.list_complete ? undefined : page.cursor;
    } while (cursor);
    return result;
}

async function readJson(req) {
    const text = await req.text();
    if (text.length > MAX_BODY) throw Object.assign(new Error('too large'), { status: 413 });
    try { return JSON.parse(text); } catch (e) { throw Object.assign(new Error('invalid JSON'), { status: 400 }); }
}

export async function handleFetch(req, env, fetchImpl) {
    const url = new URL(req.url);
    const cors = corsHeaders(req, env);

    if (req.method === 'OPTIONS') return new Response(null, { status: cors ? 204 : 403, headers: cors || {} });

    if (req.method === 'GET' && url.pathname === '/vapid-public-key') {
        if (!env.VAPID_PUBLIC_KEY) return json({ error: 'not configured' }, 503, cors);
        return json({ key: env.VAPID_PUBLIC_KEY }, 200, cors);
    }
    if (req.method === 'GET' && url.pathname === '/') {
        return new Response('Personal Trainer reminders', { headers: { 'Content-Type': 'text/plain' } });
    }

    if (req.method !== 'POST') return json({ error: 'not found' }, 404, cors);
    // Writes only from the app's own pages.
    if (!cors) return json({ error: 'origin not allowed' }, 403);

    let body;
    try { body = await readJson(req); } catch (e) { return json({ error: e.message }, e.status || 400, cors); }

    if (url.pathname === '/subscribe') {
        let rec;
        try { rec = parseSubscribe(body); } catch (e) { return json({ error: e.message }, 400, cors); }
        const key = await keyFor(rec.subscription.endpoint);
        const prev = await env.SUBS.get(key, 'json');
        rec.sent = (prev && prev.sent) || {};
        rec.created = (prev && prev.created) || new Date().toISOString();
        rec.updated = new Date().toISOString();
        await env.SUBS.put(key, JSON.stringify(rec));
        return json({ ok: true }, 200, cors);
    }

    if (url.pathname === '/unsubscribe') {
        if (!body || !validEndpoint(body.endpoint)) return json({ error: 'endpoint missing' }, 400, cors);
        await env.SUBS.delete(await keyFor(body.endpoint));
        return json({ ok: true }, 200, cors);
    }

    if (url.pathname === '/test') {
        if (!body || !validEndpoint(body.endpoint)) return json({ error: 'endpoint missing' }, 400, cors);
        const key = await keyFor(body.endpoint);
        const rec = await env.SUBS.get(key, 'json');
        if (!rec) return json({ error: 'not subscribed' }, 404, cors);
        const sent = rec.sent || {};
        if (sent.test && Date.now() - sent.test < TEST_COOLDOWN_MS) return json({ error: 'wait a minute between tests' }, 429, cors);
        const status = await sendPush(rec.subscription, {
            title: 'Reminders are working',
            body: 'This is how your planned-day reminders will look.',
            tag: 'pt-test',
            url: APP_URL
        }, vapidFrom(env), { fetchImpl });
        if (status === 404 || status === 410) {
            await env.SUBS.delete(key);
            return json({ error: 'subscription expired' }, 410, cors);
        }
        rec.sent = Object.assign({}, sent, { test: Date.now() });
        await env.SUBS.put(key, JSON.stringify(rec));
        return json({ ok: status >= 200 && status < 300, status }, 200, cors);
    }

    return json({ error: 'not found' }, 404, cors);
}

export default {
    fetch: (req, env) => handleFetch(req, env),
    scheduled: (event, env, ctx) => ctx.waitUntil(runCron(env, event.scheduledTime || Date.now()))
};
