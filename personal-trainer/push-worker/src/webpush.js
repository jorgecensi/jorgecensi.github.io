// Minimal Web Push sender for Cloudflare Workers, using only WebCrypto:
//   - VAPID (RFC 8292): an ES256 JWT in the Authorization header.
//   - Payload encryption (RFC 8291, "aes128gcm" content coding from RFC 8188).
// No npm dependencies, so `wrangler deploy` bundles nothing but this folder.

const enc = new TextEncoder();

export function b64urlEncode(bytes) {
    const b = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    let s = '';
    for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function b64urlDecode(str) {
    const pad = '='.repeat((4 - (str.length % 4)) % 4);
    const raw = atob((str + pad).replace(/-/g, '+').replace(/_/g, '/'));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
}

function concat(...parts) {
    const len = parts.reduce((t, p) => t + p.length, 0);
    const out = new Uint8Array(len);
    let o = 0;
    for (const p of parts) { out.set(p, o); o += p.length; }
    return out;
}

// HKDF (extract + expand) in one WebCrypto call.
async function hkdf(salt, ikm, info, length) {
    const key = await crypto.subtle.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
    const bits = await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info }, key, length * 8);
    return new Uint8Array(bits);
}

// The VAPID key pair as stored in secrets: base64url raw public point (65 bytes,
// uncompressed) and base64url private scalar d (32 bytes) — the same format
// `npx web-push generate-vapid-keys` prints and scripts/gen-vapid.mjs writes.
async function importVapidPrivateKey(publicB64, privateB64) {
    const pub = b64urlDecode(publicB64);
    if (pub.length !== 65 || pub[0] !== 4) throw new Error('VAPID public key must be a 65-byte uncompressed P-256 point');
    const jwk = {
        kty: 'EC', crv: 'P-256', ext: true,
        x: b64urlEncode(pub.slice(1, 33)),
        y: b64urlEncode(pub.slice(33, 65)),
        d: privateB64
    };
    return crypto.subtle.importKey('jwk', jwk, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign']);
}

export async function vapidAuthorization(endpoint, { publicKey, privateKey, subject }, nowSecs) {
    const aud = new URL(endpoint).origin;
    const exp = (nowSecs || Math.floor(Date.now() / 1000)) + 12 * 3600;
    const header = b64urlEncode(enc.encode(JSON.stringify({ typ: 'JWT', alg: 'ES256' })));
    const claims = b64urlEncode(enc.encode(JSON.stringify({ aud, exp, sub: subject })));
    const unsigned = `${header}.${claims}`;
    const key = await importVapidPrivateKey(publicKey, privateKey);
    // WebCrypto returns ECDSA signatures as raw r||s (64 bytes), which is exactly
    // what a JWT's ES256 signature is.
    const sig = new Uint8Array(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key, enc.encode(unsigned)));
    return `vapid t=${unsigned}.${b64urlEncode(sig)}, k=${publicKey}`;
}

// Encrypt `payload` (string) for a subscription's keys { p256dh, auth }.
export async function encryptPayload(payload, keys, { salt, serverKeys } = {}) {
    const uaPublic = b64urlDecode(keys.p256dh);
    const authSecret = b64urlDecode(keys.auth);
    if (uaPublic.length !== 65 || authSecret.length < 16) throw new Error('bad subscription keys');

    const as = serverKeys || await crypto.subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
    const asPublic = new Uint8Array(await crypto.subtle.exportKey('raw', as.publicKey));
    const uaKey = await crypto.subtle.importKey('raw', uaPublic, { name: 'ECDH', namedCurve: 'P-256' }, false, []);
    const ecdhSecret = new Uint8Array(await crypto.subtle.deriveBits({ name: 'ECDH', public: uaKey }, as.privateKey, 256));

    // RFC 8291 §3.4: combine the ECDH secret with the auth secret.
    const keyInfo = concat(enc.encode('WebPush: info\0'), uaPublic, asPublic);
    const ikm = await hkdf(authSecret, ecdhSecret, keyInfo, 32);

    // RFC 8188: content-encryption key and nonce from a fresh salt.
    salt = salt || crypto.getRandomValues(new Uint8Array(16));
    const cek = await hkdf(salt, ikm, enc.encode('Content-Encoding: aes128gcm\0'), 16);
    const nonce = await hkdf(salt, ikm, enc.encode('Content-Encoding: nonce\0'), 12);

    // One record: the payload followed by the 0x02 "last record" delimiter.
    const plaintext = concat(enc.encode(payload), new Uint8Array([2]));
    const aesKey = await crypto.subtle.importKey('raw', cek, 'AES-GCM', false, ['encrypt']);
    const ciphertext = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce }, aesKey, plaintext));

    // Header: salt (16) | record size (4, big-endian) | key id length (1) | key id (65).
    const rs = 4096;
    const header = new Uint8Array(16 + 4 + 1 + asPublic.length);
    header.set(salt, 0);
    new DataView(header.buffer).setUint32(16, rs);
    header[20] = asPublic.length;
    header.set(asPublic, 21);
    return concat(header, ciphertext);
}

// Send one push. Resolves to the push service's status code: 201 is delivered,
// 404/410 mean the subscription is gone and should be forgotten.
export async function sendPush(subscription, payloadObj, vapid, { ttl = 4 * 3600, fetchImpl = fetch } = {}) {
    const body = await encryptPayload(JSON.stringify(payloadObj), subscription.keys);
    const res = await fetchImpl(subscription.endpoint, {
        method: 'POST',
        headers: {
            Authorization: await vapidAuthorization(subscription.endpoint, vapid),
            'Content-Encoding': 'aes128gcm',
            'Content-Type': 'application/octet-stream',
            TTL: String(ttl),
            Urgency: 'normal'
        },
        body
    });
    return res.status;
}
