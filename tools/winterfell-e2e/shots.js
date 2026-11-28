#!/usr/bin/env node
// Screenshots of every act on both quality paths, plus a frame-rate reading per scene.
// Not a spec (run.sh only runs *.spec.js). Build the site first (run.sh does), then:
//
//   node shots.js --out <dir>                 # SwiftShader, both quality paths
//   node shots.js --out <dir> --gpu           # this machine's real GPU, vsync off, with frame rates
//   node shots.js --out <dir> --q high --only a5-dawn,a1-lit
//
// Serves ../../_site itself (PORT, default 4018). Writes <scene>-<q>.png and fps.json into --out.
const path = require('path');
const fs = require('fs');
const http = require('http');
const { chromium } = require('playwright');

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf('--' + name); return i < 0 ? dflt : args[i + 1]; };
const flag = (name) => args.includes('--' + name);
const OUT = path.resolve(opt('out', 'shots'));
const GPU = flag('gpu');
const QS = (opt('q', 'both') === 'both' ? ['high', 'low'] : [opt('q')]);
const ONLY = opt('only', '') ? opt('only').split(',') : null;
const W = +opt('w', 1280), H = +opt('h', 720);
const PORT = +(process.env.PORT || 4018);
const SITE = path.resolve(__dirname, '../../_site');

// A tiny static server, so this runs the same on Linux, macOS and Windows.
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png', '.ico': 'image/x-icon',
    '.glb': 'model/gltf-binary', '.webp': 'image/webp', '.jpg': 'image/jpeg', '.ktx2': 'image/ktx2', '.css': 'text/css', '.wasm': 'application/wasm' };
function serve() {
    return http.createServer((req, res) => {
        let p = decodeURIComponent(req.url.split('?')[0]);
        if (p.endsWith('/')) p += 'index.html';
        const f = path.join(SITE, p);
        if (!f.startsWith(SITE) || !fs.existsSync(f)) { res.writeHead(404); res.end(); return; }
        res.writeHead(200, { 'Content-Type': TYPES[path.extname(f)] || 'application/octet-stream' });
        fs.createReadStream(f).pipe(res);
    }).listen(PORT, '127.0.0.1');
}

// Each scene stages the game through the debug hook (window.__winterfell, called `w` in the page).
// `setup` runs in the page and may return a promise. The real-time loop is stopped by the first step().
const SCENES = {
    'menu': { setup: () => {} },
    'a1-lit': { setup: (w) => { w.start(1); w.step(6 * 60); w.look(0.15, -0.05); } },
    'a1-charge': { setup: (w) => { w.start(1); w.god(); w.step(13 * 60); w.look(0.3, 0); } },
    'a1-clash': { setup: (w) => { w.start(1); w.god(); w.bot(); for (let i = 0; i < 4000 && w.state.phase !== 'clash'; i++) w.step(10); w.step(4 * 60); w.bot(false); w.look(w.P.yaw, -0.05); } },
    'a2-hold': { setup: (w) => { w.start(2); w.god(); w.step(18 * 60); w.look(0.1, 0); } },
    'a2-trench': { setup: (w) => {
        w.start(2); w.god(); w.G.t = 74.9; w.step(10); w.P.x = 2; w.P.z = 16; for (let i = 0; i < 200 && !w.state.trenchLit; i++) w.step(5);
        w.P.x = 6; w.P.z = 18; w.step(60); w.look(0.25, -0.05);
    } },
    'a3-gate': { setup: (w) => { w.start(3); w.god(); w.step(90); w.P.x = 3; w.P.z = 52; w.look(0.12, 0.12); } },
    'a3-yard': { setup: (w) => { w.start(3); w.god(); w.step(90); w.P.x = 8; w.P.z = 66; w.look(-2.45, 0.08); } },
    'a3-keep': { setup: (w) => { w.start(3); w.god(); w.step(90); w.P.x = 54; w.P.z = 104; w.look(-2.75, 0.18); } },
    'a4-halls': { setup: (w) => { w.start(4); w.god(); w.step(40); w.look(0, 0.02); } },
    'a5-grove': { setup: (w) => { w.start(5); w.god(); w.step(150); w.look(0, 0.12); } },
    'a5-tree': { setup: (w) => { w.start(5); w.god(); w.step(30); w.P.x = -44; w.P.z = 85; w.look(-0.7, 0.32); } },
    'a5-dawn': { setup: (w) => { w.start(5); w.god(); w.bot(); for (let i = 0; i < 6000 && w.state.phase !== 'dawn'; i++) w.step(10); w.step(6 * 60); } }
};

async function frameRate(page, ms = 2500) {
    return page.evaluate((ms) => new Promise((done) => {
        const times = []; let last = performance.now(); const t0 = last;
        const f = (now) => { times.push(now - last); last = now; if (now - t0 < ms) requestAnimationFrame(f); else {
            times.sort((a, b) => a - b);
            done({ fps: +(times.length / (ms / 1000)).toFixed(1), p50ms: +times[times.length >> 1].toFixed(2), p95ms: +times[Math.floor(times.length * 0.95)].toFixed(2) });
        } };
        requestAnimationFrame(f);
    }), ms);
}

(async () => {
    fs.mkdirSync(OUT, { recursive: true });
    const server = serve();
    const gl = GPU
        ? ['--use-angle=' + (process.platform === 'win32' ? 'd3d11' : process.platform === 'darwin' ? 'metal' : 'gl'), '--enable-gpu', '--ignore-gpu-blocklist', '--disable-gpu-vsync', '--disable-frame-rate-limit']
        : ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'];
    const browser = await chromium.launch({ args: gl });
    const results = {};
    let failed = 0;
    for (const q of QS) for (const [name, sc] of Object.entries(SCENES)) {
        if (ONLY && !ONLY.includes(name)) continue;
        const ctx = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1, serviceWorkers: 'block' });
        const page = await ctx.newPage();
        const errors = [];
        page.on('pageerror', (e) => errors.push(String(e)));
        page.on('console', (m) => { if (m.type() === 'error' && !/Service Worker|GL Driver|GPU stall|swiftshader/i.test(m.text())) errors.push(m.text().slice(0, 300)); });
        try {
            await page.goto(`http://127.0.0.1:${PORT}/winterfell/?debug=1&q=${q}`);
            await page.waitForFunction(() => window.__winterfell, null, { timeout: 30000 });
            await page.evaluate(() => window.__winterfell.ready && window.__winterfell.ready());
            await page.evaluate(`(${sc.setup.toString()})(window.__winterfell)`);
            await page.waitForTimeout(900);     // let the swing settle, doors swing and textures upload
            const hide = name === 'menu' ? null : await page.addStyleTag({ content: '#card, #sub, #keys { visibility: hidden !important; }' });
            await page.screenshot({ path: path.join(OUT, `${name}-${q}.png`) });
            if (hide) await hide.evaluate((el) => el.remove());
            const fr = await frameRate(page, GPU ? 2500 : 1200);
            const st = await page.evaluate(() => window.__winterfell.state);
            results[`${name}-${q}`] = Object.assign(fr, { phase: st.phase, x: +st.x.toFixed(2), z: +st.z.toFixed(2), errors: errors.length });
            console.log(`${name}-${q}`.padEnd(16), JSON.stringify(results[`${name}-${q}`]), errors.length ? '\n   ' + errors.join('\n   ') : '');
            if (errors.length) failed++;
        } catch (e) {
            failed++;
            console.log(`${name}-${q}`.padEnd(16), 'FAILED', e.message.split('\n')[0]);
        }
        await ctx.close();
    }
    fs.writeFileSync(path.join(OUT, 'fps.json'), JSON.stringify({ gpu: GPU, size: [W, H], results }, null, 1));
    await browser.close();
    server.close();
    process.exit(failed ? 1 : 0);
})();
