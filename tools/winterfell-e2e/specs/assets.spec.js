// Assets baked in Blender (tools/winterfell-blender): on both quality paths the lightmaps, the sky panorama, the
// modelled weirwood, the baked stone, the props and the weapons load and are used, no lightmap is stale against game.js's geometry, and every
// baked file is in the service worker's precache list.
const fs = require('fs');
const path = require('path');
const { run, assert } = require('./_helpers');

const WF = path.resolve(__dirname, '../../../winterfell');
const BAKED_DIRS = ['sky', 'lightmaps', 'textures', 'models'];

run('assets', async ({ page }) => {
  // Every baked file is precached (sw.js filters the desktop-sized ones out on phones at install time).
  const sw = fs.readFileSync(path.join(WF, 'sw.js'), 'utf8');
  const files = (d) => fs.readdirSync(path.join(WF, d), { withFileTypes: true })
    .flatMap((e) => (e.isDirectory() ? files(`${d}/${e.name}`) : [`${d}/${e.name}`]));
  for (const d of BAKED_DIRS) {
    for (const f of files(d)) assert(sw.includes(`'/winterfell/${f}'`), `winterfell/${f} is not in PRECACHE_URLS in sw.js`);
  }

  const warnings = [];
  page.on('console', (m) => { if (m.type() === 'warning') warnings.push(m.text()); });
  const port = process.env.PORT || 4016;
  for (const q of ['high', 'low']) {
    warnings.length = 0;
    await page.goto(`http://localhost:${port}/winterfell/?debug=1&q=${q}`);
    await page.waitForFunction(() => window.__winterfell, null, { timeout: 15000 });
    await page.evaluate(() => window.__winterfell.ready());
    const a = await page.evaluate(() => window.__winterfell.assets());
    const want = ['yard', 'castle-stone', 'castle-dark', 'castle-roof', 'keep-porch', 'halls-walls', 'halls-floor',
      'halls-ceiling', 'halls-wood', 'halls-lintels'];
    for (const k of want) assert(a.lightmapped.includes(k), `${q}: ${k} has no lightmap (${a.lightmapped.join(', ')})`);
    assert(a.sky, `${q}: the sky panorama is not in use`);
    assert(a.weirwood, `${q}: the modelled weirwood did not replace the procedural one`);
    assert(a.stone, `${q}: the baked stone textures are not in use`);
    assert(a.ice, `${q}: the ice blade has no normal map`);
    const missing = a.propsWanted.filter((p) => !a.props.includes(p));
    assert(missing.length === 0 && !a.standins, `${q}: props not drawn: ${missing.join(', ') || 'stand-ins still up'}`);
    const bare = ['arakh', 'spear', 'sword', 'torch', 'dagger', 'bow'].filter((w) => !a.weapons.includes(w));
    assert(bare.length === 0, `${q}: still the procedural ${bare.join(', ')}`);
    const bad = warnings.filter((w) => /stale|failed|could not load|no lightmaps/i.test(w));
    assert(bad.length === 0, `${q}: asset warnings:\n  ` + bad.join('\n  '));
  }
});
