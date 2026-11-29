#!/usr/bin/env node
// Download the source models listed in props.json and weapons.json from Poly Haven (CC0) into build/polyhaven/<id>/,
// as glTF with 1k textures, checking every file against the MD5 the API publishes. Files already there with the right
// MD5 are kept.
//
//   node fetch_polyhaven.js [build/polyhaven] [list.json ...]     (default: props.json weapons.json)
//
// No dependencies: Node 18+ (global fetch).
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const OUT = path.resolve(process.argv[2] || path.join(__dirname, 'build', 'polyhaven'));
const RES = '1k';
const API = 'https://api.polyhaven.com';
const HEADERS = { 'User-Agent': 'winterfell-asset-fetch' };
const LISTS = process.argv.length > 3 ? process.argv.slice(3) : ['props.json', 'weapons.json'];
// Every entry with an `id`, from each list's "props" or "weapons" table.
const sources = LISTS.flatMap((f) => { const j = JSON.parse(fs.readFileSync(path.resolve(__dirname, f), 'utf8'));
    return Object.values(j.props || j.weapons || {}).filter((p) => p.id); });

const md5 = (buf) => crypto.createHash('md5').update(buf).digest('hex');
async function get(url) {
    for (let i = 0; ; i++) {
        try {
            const res = await fetch(url, { headers: HEADERS });
            if (!res.ok) throw new Error(res.status + ' ' + url);
            return Buffer.from(await res.arrayBuffer());
        } catch (e) {
            if (i >= 3) throw e;
            await new Promise((r) => setTimeout(r, 1000 * 2 ** i));
        }
    }
}
async function file(dir, rel, { url, md5: sum }) {
    // The API names files relative to the .gltf; keep that layout, and never write outside this asset's folder.
    const dest = path.resolve(dir, rel);
    if (!dest.startsWith(dir + path.sep)) throw new Error('unsafe path ' + rel);
    if (fs.existsSync(dest) && md5(fs.readFileSync(dest)) === sum) return false;
    const buf = await get(url);
    if (md5(buf) !== sum) throw new Error('MD5 mismatch for ' + url);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.writeFileSync(dest, buf);
    return true;
}

(async () => {
    const ids = [...new Set(sources.map((p) => p.id))];
    for (const id of ids) {
        const info = JSON.parse((await get(`${API}/info/${id}`)).toString());
        const files = JSON.parse((await get(`${API}/files/${id}`)).toString());
        const g = files.gltf && files.gltf[RES] && files.gltf[RES].gltf;
        if (!g) throw new Error(`${id}: no ${RES} glTF`);
        const dir = path.join(OUT, id);
        let n = await file(dir, `${id}.gltf`, g) ? 1 : 0;
        for (const [rel, f] of Object.entries(g.include || {})) n += await file(dir, rel, f) ? 1 : 0;
        fs.writeFileSync(path.join(dir, 'source.json'), JSON.stringify({ id, name: info.name, authors: Object.keys(info.authors || {}),
            license: 'CC0', url: `https://polyhaven.com/a/${id}` }, null, 2));
        console.log(`[fetch] ${id}: ${n ? n + ' file(s) downloaded' : 'up to date'} (${info.name}, by ${Object.keys(info.authors || {}).join(', ')})`);
    }
})().catch((e) => { console.error(e.message); process.exit(1); });
