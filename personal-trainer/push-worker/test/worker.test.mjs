// npm test (node --test test/*.test.mjs)  (Node 18+; no dependencies)
import test from 'node:test';
import assert from 'node:assert/strict';
import { encryptPayload, vapidAuthorization, b64urlDecode, b64urlEncode } from '../src/webpush.js';
import { decide, runCron, handleFetch, localParts, mondayOf, parseSubscribe } from '../src/index.js';

const { subtle } = globalThis.crypto;

async function ecdhKeyFromRaw(pubB64, dB64) {
    const pub = b64urlDecode(pubB64);
    const jwk = { kty: 'EC', crv: 'P-256', x: b64urlEncode(pub.slice(1, 33)), y: b64urlEncode(pub.slice(33)), d: dB64, ext: true };
    const privateKey = await subtle.importKey('jwk', jwk, { name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
    const publicKey = await subtle.importKey('raw', pub, { name: 'ECDH', namedCurve: 'P-256' }, true, []);
    return { privateKey, publicKey };
}

// RFC 8291, Appendix A: a fixed example with known keys, salt and output.
test('encryption matches the RFC 8291 test vector', async () => {
    const serverKeys = await ecdhKeyFromRaw(
        'BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8',
        'yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw');
    const body = await encryptPayload('When I grow up, I want to be a watermelon', {
        p256dh: 'BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4',
        auth: 'BTBZMqHH6r4Tts7J_aSIgg'
    }, { salt: b64urlDecode('DGv6ra1nlYgDCS1FRnbzlw'), serverKeys });
    assert.equal(b64urlEncode(body),
        'DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN');
});

test('VAPID JWT verifies with the public key', async () => {
    const kp = await subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
    const publicKey = b64urlEncode(new Uint8Array(await subtle.exportKey('raw', kp.publicKey)));
    const privateKey = (await subtle.exportKey('jwk', kp.privateKey)).d;
    const auth = await vapidAuthorization('https://fcm.googleapis.com/fcm/send/abc', { publicKey, privateKey, subject: 'https://example.com/' }, 1000);
    const m = auth.match(/^vapid t=([^.]+)\.([^.]+)\.([^,]+), k=(.+)$/);
    assert.ok(m, auth);
    assert.equal(m[4], publicKey);
    const claims = JSON.parse(Buffer.from(m[2], 'base64url').toString());
    assert.deepEqual(claims, { aud: 'https://fcm.googleapis.com', exp: 1000 + 12 * 3600, sub: 'https://example.com/' });
    const ok = await subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, kp.publicKey, b64urlDecode(m[3]), new TextEncoder().encode(`${m[1]}.${m[2]}`));
    assert.ok(ok);
});

test('local time parts and Monday of the week', () => {
    // 2026-12-17 08:00 UTC is Thursday 18:00 in Brisbane (UTC+10, no DST).
    const lp = localParts(Date.UTC(2026, 11, 17, 8, 0), 'Australia/Brisbane');
    assert.deepEqual(lp, { date: '2026-12-17', weekday: 3, minutes: 18 * 60 });
    assert.equal(mondayOf('2026-12-17', 3), '2026-12-14');
    assert.equal(mondayOf('2027-01-03', 6), '2026-12-28');
});

const TZ = 'Australia/Brisbane';
const at = (y, mo, d, h, mi) => Date.UTC(y, mo - 1, d, h - 10, mi); // Brisbane wall clock -> ts
const baseRec = () => ({ plan: { days: [0, 2, 4], time: '07:00' }, tz: TZ, goal: 3, done: 1, week: '2026-12-14', lastDay: '2026-12-14', sent: {} });

test('planned-day reminder: in window, once, not after training', () => {
    const rec = baseRec();
    assert.equal(decide(rec, at(2026, 12, 16, 6, 59)), null, 'before the planned time');
    const d = decide(rec, at(2026, 12, 16, 7, 10)); // Wed 7:10
    assert.equal(d.mark.plan, '2026-12-16');
    assert.match(d.message.body, /1 of 3 this week/);
    assert.equal(decide(rec, at(2026, 12, 16, 7, 31)), null, 'window is 30 minutes');
    assert.equal(decide(Object.assign(baseRec(), { sent: { plan: '2026-12-16' } }), at(2026, 12, 16, 7, 20)), null, 'already sent today');
    assert.equal(decide(Object.assign(baseRec(), { lastDay: '2026-12-16' }), at(2026, 12, 16, 7, 10)), null, 'trained today');
    assert.equal(decide(baseRec(), at(2026, 12, 15, 7, 10)), null, 'Tuesday is not planned');
});

test('weekly nudge: only when behind, once a week, Thu-Sat 6 pm', () => {
    // Thu 18:05, 1 of 3 done, 2 to go, 3 days after today -> not behind yet.
    assert.equal(decide(baseRec(), at(2026, 12, 17, 18, 5)), null);
    // Sat 18:05, 1 of 3: 2 to go, 1 day after today -> nudge.
    const d = decide(baseRec(), at(2026, 12, 19, 18, 5));
    assert.equal(d.mark.nudge, '2026-12-14');
    assert.match(d.message.title, /1 of 3/);
    assert.equal(decide(Object.assign(baseRec(), { sent: { nudge: '2026-12-14' } }), at(2026, 12, 19, 18, 5)), null, 'once a week');
    assert.equal(decide(Object.assign(baseRec(), { done: 3 }), at(2026, 12, 19, 18, 5)), null, 'goal met');
    // A count from last week means 0 done this week.
    const stale = Object.assign(baseRec(), { week: '2026-12-07', done: 3, lastDay: '2026-12-11' });
    assert.ok(decide(stale, at(2026, 12, 18, 18, 5)), 'Fri, 0 of 3 with 2 days after today');
});

function fakeKV() {
    const m = new Map();
    return {
        m,
        async get(k, type) { const v = m.get(k); return v === undefined ? null : (type === 'json' ? JSON.parse(v) : v); },
        async put(k, v) { m.set(k, v); },
        async delete(k) { m.delete(k); },
        async list({ prefix }) { return { keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }; }
    };
}

async function testEnv() {
    const kp = await subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
    return {
        SUBS: fakeKV(),
        ALLOWED_ORIGINS: 'https://jorgecensi.com',
        VAPID_SUBJECT: 'https://jorgecensi.com/personal-trainer/',
        VAPID_PUBLIC_KEY: b64urlEncode(new Uint8Array(await subtle.exportKey('raw', kp.publicKey))),
        VAPID_PRIVATE_KEY: (await subtle.exportKey('jwk', kp.privateKey)).d
    };
}

async function browserSubscription() {
    const ua = await subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
    return {
        endpoint: 'https://fcm.googleapis.com/fcm/send/test-' + Math.random().toString(36).slice(2),
        keys: {
            p256dh: b64urlEncode(new Uint8Array(await subtle.exportKey('raw', ua.publicKey))),
            auth: b64urlEncode(crypto.getRandomValues(new Uint8Array(16)))
        }
    };
}

const post = (path, body, origin = 'https://jorgecensi.com') => new Request('https://pt-push.jorgecensi.com' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Origin: origin }, body: JSON.stringify(body)
});

test('subscribe, cron send, mark, expire', async () => {
    const env = await testEnv();
    const sub = await browserSubscription();
    const payload = { subscription: sub, plan: { days: [2], time: '07:00' }, tz: TZ, goal: 3, done: 0, week: '2026-12-14', lastDay: null };

    let res = await handleFetch(post('/subscribe', payload, 'https://evil.example'), env);
    assert.equal(res.status, 403, 'other origins refused');
    res = await handleFetch(post('/subscribe', Object.assign({}, payload, { subscription: Object.assign({}, sub, { endpoint: 'https://example.com/x' }) })), env);
    assert.equal(res.status, 400, 'non push-service endpoints refused');
    res = await handleFetch(post('/subscribe', payload), env);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get('Access-Control-Allow-Origin'), 'https://jorgecensi.com');
    assert.equal(env.SUBS.m.size, 1);

    const calls = [];
    const fetchOk = async (url, init) => { calls.push({ url, init }); return new Response(null, { status: 201 }); };
    let r = await runCron(env, at(2026, 12, 16, 7, 5), fetchOk);
    assert.deepEqual(r, { checked: 1, sent: 1, removed: 0, failed: 0 });
    assert.equal(calls[0].url, sub.endpoint);
    assert.equal(calls[0].init.headers['Content-Encoding'], 'aes128gcm');
    assert.match(calls[0].init.headers.Authorization, /^vapid t=.+, k=/);
    r = await runCron(env, at(2026, 12, 16, 7, 20), fetchOk);
    assert.equal(r.sent, 0, 'not sent twice in one day');

    // Re-subscribing (a sync after a workout) keeps the sent marks.
    await handleFetch(post('/subscribe', Object.assign({}, payload, { done: 1, lastDay: '2026-12-16' })), env);
    const stored = JSON.parse([...env.SUBS.m.values()][0]);
    assert.equal(stored.sent.plan, '2026-12-16');
    assert.equal(stored.done, 1);

    // A gone subscription is forgotten.
    await handleFetch(post('/subscribe', Object.assign({}, payload, { plan: { days: [3], time: '07:00' } })), env);
    r = await runCron(env, at(2026, 12, 17, 7, 5), async () => new Response(null, { status: 410 }));
    assert.equal(r.removed, 1);
    assert.equal(env.SUBS.m.size, 0);
});

test('unsubscribe and test endpoint', async () => {
    const env = await testEnv();
    const sub = await browserSubscription();
    await handleFetch(post('/subscribe', { subscription: sub, plan: { days: [], time: '07:00' }, tz: TZ, goal: 3, done: 0, week: '2026-12-14', lastDay: null }), env);
    let n = 0;
    let res = await handleFetch(post('/test', { endpoint: sub.endpoint }), env, async () => { n++; return new Response(null, { status: 201 }); });
    assert.equal(res.status, 200);
    assert.equal(n, 1);
    res = await handleFetch(post('/test', { endpoint: sub.endpoint }), env, async () => new Response(null, { status: 201 }));
    assert.equal(res.status, 429, 'tests are rate limited');
    res = await handleFetch(post('/unsubscribe', { endpoint: sub.endpoint }), env);
    assert.equal(res.status, 200);
    assert.equal(env.SUBS.m.size, 0);
    res = await handleFetch(new Request('https://pt-push.jorgecensi.com/vapid-public-key', { headers: { Origin: 'https://jorgecensi.com' } }), env);
    assert.equal((await res.json()).key, env.VAPID_PUBLIC_KEY);
});

test('subscribe validation', () => {
    assert.throws(() => parseSubscribe({}), /endpoint/);
});
