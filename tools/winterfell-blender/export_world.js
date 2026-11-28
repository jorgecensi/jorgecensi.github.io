#!/usr/bin/env node
// Dump the game's static world (as game.js builds it from its layout constants) for Blender to bake.
//   node export_world.js [out.json]      default: build/world.json
// Needs the site built (_site/) and the Playwright install in ../winterfell-e2e (npm install there first).
const path = require('path');
const fs = require('fs');
const http = require('http');
const { chromium } = require(path.join(__dirname, '../winterfell-e2e/node_modules/playwright'));

const SITE = path.resolve(__dirname, '../../_site');
const OUT = path.resolve(process.argv[2] || path.join(__dirname, 'build/world.json'));
const PORT = +(process.env.PORT || 4020);

const server = http.createServer((req, res) => {
    let p = decodeURIComponent(req.url.split('?')[0]);
    if (p.endsWith('/')) p += 'index.html';
    const f = path.join(SITE, p);
    if (!f.startsWith(SITE) || !fs.existsSync(f)) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': f.endsWith('.js') ? 'text/javascript' : f.endsWith('.html') ? 'text/html' : 'application/octet-stream' });
    fs.createReadStream(f).pipe(res);
}).listen(PORT, '127.0.0.1');

(async () => {
    const gl = process.platform === 'win32' ? '--use-angle=swiftshader' : '--use-gl=swiftshader';
    const browser = await chromium.launch({ args: [gl, '--enable-unsafe-swiftshader'] });
    const page = await (await browser.newContext({ serviceWorkers: 'block' })).newPage();
    // Baked meshes would replace the procedural ones; ?nobake keeps the dump independent of any earlier bake.
    await page.goto(`http://127.0.0.1:${PORT}/winterfell/?debug=1&q=high&nobake=1`);
    await page.waitForFunction(() => window.__winterfell, null, { timeout: 30000 });
    const dump = await page.evaluate(() => window.__winterfell.bakeDump());
    fs.mkdirSync(path.dirname(OUT), { recursive: true });
    fs.writeFileSync(OUT, JSON.stringify(dump));
    for (const [k, m] of Object.entries(dump.meshes)) console.log(k.padEnd(16), (m.position.length / 9) + ' triangles', m.map || '', m.emissive ? '(emissive)' : '');
    console.log(dump.braziers.length + ' braziers ->', OUT);
    await browser.close();
    server.close();
})();
