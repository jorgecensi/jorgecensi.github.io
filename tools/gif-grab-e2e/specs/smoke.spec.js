// End to end: link → lookup → save MP4 → convert to .gif, the save-by-hand fallback,
// the per-device steps, and the lookup fallbacks and errors.
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { launch, assert, fxPost, fxGif, CLIP, VIDEO_URL, PHOTO_URL } = require('./_helpers');

(async () => {
  const t = await launch();
  const { page, api, calls, referers, ev, open, status, submit, waitStatus, shot, noHScroll } = t;
  try {
    await open();

    // ── Link parsing ──
    const ids = await ev(() => [
      'https://x.com/someone/status/1790000000000000001?s=20',
      'https://twitter.com/someone/status/1790000000000000002/photo/1',
      'Look at this https://x.com/someone/status/1790000000000000003',
      'https://mobile.twitter.com/i/web/status/1790000000000000004',
      'https://fxtwitter.com/a/status/1790000000000000005',
      '1790000000000000006',
      'https://x.com/someone',
      'hello',
    ].map(window.__gifGrab.parseId));
    assert(JSON.stringify(ids) === JSON.stringify(['1790000000000000001', '1790000000000000002', '1790000000000000003', '1790000000000000004', '1790000000000000005', '1790000000000000006', null, null]), 'parseId: ' + JSON.stringify(ids));

    await submit('https://x.com/someone');
    assert(/doesn’t look like a link/.test(await status()), 'bad link message: ' + await status());
    await submit('https://t.co/abc123');
    assert(/t\.co/.test(await status()), 't.co message: ' + await status());
    console.log('ok parse + bad links');

    // ── Happy path ──
    await submit('https://x.com/tester/status/1790000000000000001?s=20');
    await waitStatus(/Found a GIF/);
    assert(calls[0] === 'fx', 'asked FxTwitter first');
    assert(await page.isVisible('.media[data-kind="gif"] video'), 'preview video shown');
    assert(/Test Person/.test(await page.textContent('.post-meta')), 'author shown');
    assert(!(await page.$eval('details.guide', (d) => d.open)), 'save-by-hand panel starts closed');
    await noHScroll();
    await shot('found');

    const [mp4] = await Promise.all([page.waitForEvent('download'), page.click('[data-act="save-mp4"]')]);
    assert(mp4.suggestedFilename() === 'tester-1790000000000000001.mp4', 'mp4 name ' + mp4.suggestedFilename());
    const mp4Path = path.join(os.tmpdir(), `gg-${process.pid}.mp4`);
    await mp4.saveAs(mp4Path);
    assert(fs.statSync(mp4Path).size === fs.statSync(CLIP).size, 'mp4 bytes match the source');
    console.log('ok save mp4');

    await page.selectOption('[data-opt="size"]', '320');
    await page.selectOption('[data-opt="fps"]', '10');
    await page.click('[data-act="make-gif"]');
    await page.waitForSelector('.result:not([hidden]) img', { timeout: 60000 });
    const info = await page.textContent('[data-gif-info]');
    assert(/320 × 180/.test(info), 'gif info ' + info);
    assert(!/\bnull\b|undefined/.test(await page.textContent('.result')), 'stray null/undefined in the result card');
    await noHScroll();
    await shot('converted');

    const [gif] = await Promise.all([page.waitForEvent('download'), page.click('[data-act="save-gif"]')]);
    assert(gif.suggestedFilename() === 'tester-1790000000000000001.gif', 'gif name ' + gif.suggestedFilename());
    const gifPath = path.join(os.tmpdir(), `gg-${process.pid}.gif`);
    await gif.saveAs(gifPath);
    assert(fs.readFileSync(gifPath).subarray(0, 6).toString('latin1') === 'GIF89a', 'gif header');
    // Independent decode with Pillow, compared frame by frame with ffmpeg's decode of the clip.
    const check = JSON.parse(execFileSync('python3', ['-I', path.join(__dirname, '..', 'check_gif.py'), gifPath, CLIP, '10', '320']).toString());
    assert(check.frames >= 10 && Math.abs(check.ms - 2000) <= 20, 'gif frames/duration ' + JSON.stringify(check));
    const decoded = await ev(async () => {
      const img = document.querySelector('.result img');
      await img.decode();
      return [img.naturalWidth, img.naturalHeight];
    });
    assert(decoded[0] === 320 && decoded[1] === 180, 'chromium decode ' + decoded);
    console.log('ok make gif', JSON.stringify(check), fs.statSync(gifPath).size, 'bytes');

    // X answers 403 to any Referer but its own: nothing the page loads from it may carry one.
    assert(referers.length === 0, 'requests to video.twimg.com sent a Referer: ' + referers.join(', '));
    console.log('ok no referer');

    // ── Cancel ──
    await page.selectOption('[data-opt="size"]', '720');
    await page.click('[data-act="make-gif"]');
    await page.click('[data-act="cancel"]');
    await page.waitForFunction(() => /Cancelled/.test(document.querySelector('.progress').textContent), null, { timeout: 10000 });
    console.log('ok cancel');

    // ── Download blocked → the save-by-hand panel opens with the reason ──
    api.fx = (id) => ({ status: 200, body: fxPost(id, [{ type: 'gif', url: 'https://video.twimg.com/tweet_video/Blocked.mp4', width: 320, height: 180 }]) });
    await submit('https://x.com/tester/status/1790000000000000008');
    await waitStatus(/Found a GIF/);
    await page.click('[data-act="save-mp4"]');
    await page.waitForFunction(() => document.querySelector('details.guide').open, null, { timeout: 10000 });
    const fail = await page.textContent('details.guide .fail');
    assert(/Couldn’t download it here \(.+\)/.test(fail), 'failure reason shown: ' + fail);
    const link = await page.$eval('[data-act="open-video"]', (a) => ({ href: a.href, target: a.target, rel: a.rel }));
    assert(link.href === 'https://video.twimg.com/tweet_video/Blocked.mp4' && link.target === '_blank' && /noreferrer/.test(link.rel), 'open-video link ' + JSON.stringify(link));
    assert(/Save link as/.test(await page.textContent('details.guide ol')), 'desktop steps');
    await page.click('[data-act="copy"]');
    await page.waitForFunction(() => /Copied/.test(document.querySelector('[data-act="copy"]').textContent));
    assert(await ev(() => navigator.clipboard.readText()) === 'https://video.twimg.com/tweet_video/Blocked.mp4', 'copied the video link');
    await noHScroll();
    await shot('blocked');
    console.log('ok blocked fallback');

    // ── FxTwitter down → vxTwitter ──
    calls.length = 0;
    api.fx = () => ({ status: 500, body: {} });
    await submit('https://x.com/tester/status/1790000000000000002');
    await waitStatus(/Found a GIF/);
    const apis = calls.filter((c) => c === 'fx' || c === 'vx').join();
    assert(apis === 'fx,vx', 'fell back to vx: ' + apis);
    console.log('ok vx fallback');

    // ── Not found on both ──
    api.fx = () => ({ status: 404, body: { code: 404, message: 'NOT_FOUND' } });
    api.vx = () => ({ status: 404, body: {} });
    await submit('https://x.com/tester/status/1790000000000000003');
    await waitStatus(/Couldn’t find that post/);
    assert((await page.$$('.media')).length === 0, 'no media after not found');
    console.log('ok not found');

    // ── Photo-only post ──
    api.fx = (id) => ({ status: 200, body: fxPost(id, [{ type: 'photo', url: PHOTO_URL, width: 1, height: 1 }]) });
    await submit('https://x.com/tester/status/1790000000000000004');
    await waitStatus(/No GIF in that post/);
    const src = await page.getAttribute('.media[data-kind="photo"] img', 'src');
    assert(src === 'https://pbs.twimg.com/media/TestPic?format=jpg&name=orig', 'original-size image ' + src);
    const [pic] = await Promise.all([page.waitForEvent('download'), page.click('[data-act="save-photo"]')]);
    assert(pic.suggestedFilename() === 'tester-1790000000000000004.png', 'photo name ' + pic.suggestedFilename());
    assert(!(await page.$('[data-act="open-video"]')), 'no open-video on photos');
    assert(!(await page.$('[data-act="save-all"]')), 'no save-all for a single image');
    console.log('ok photo post');

    // ── Several images → Save all as one .zip on a computer ──
    const pics = (names) => names.map((n) => ({ type: 'photo', url: `https://pbs.twimg.com/media/${n}.jpg`, width: 1, height: 1 }));
    api.fx = (id) => ({ status: 200, body: fxPost(id, pics(['PicA', 'PicB', 'PicC'])) });
    await submit('https://x.com/tester/status/1790000000000000009');
    await waitStatus(/It has 3 images/);
    await page.waitForSelector('[data-act="save-all"]:not([disabled])');
    assert(/Save all 3 images/.test(await page.textContent('[data-act="save-all"]')), 'save-all label');
    await noHScroll();
    await shot('save-all');
    const [zip] = await Promise.all([page.waitForEvent('download'), page.click('[data-act="save-all"]')]);
    assert(zip.suggestedFilename() === 'tester-1790000000000000009-images.zip', 'zip name ' + zip.suggestedFilename());
    const zipPath = path.join(os.tmpdir(), `gg-${process.pid}.zip`);
    await zip.saveAs(zipPath);
    // Python's zipfile checks the headers and every CRC.
    const z = JSON.parse(execFileSync('python3', ['-I', '-c',
      'import json,sys,zipfile\nz=zipfile.ZipFile(sys.argv[1])\nprint(json.dumps({"bad":z.testzip(),"names":z.namelist(),"sizes":[i.file_size for i in z.infolist()]}))',
      zipPath]).toString());
    assert(z.bad === null, 'zip CRC check failed on ' + z.bad);
    assert(JSON.stringify(z.names) === JSON.stringify(['tester-1790000000000000009-1.png', 'tester-1790000000000000009-2.png', 'tester-1790000000000000009-3.png']), 'zip names ' + z.names);
    assert(z.sizes.every((n) => n === 70), 'zip entry sizes ' + z.sizes);
    console.log('ok save all (zip)');

    // ── One image fails to load: Save all takes the rest and says so ──
    api.fx = (id) => ({ status: 200, body: fxPost(id, pics(['PicD', 'Missing1', 'PicE'])) });
    await submit('https://x.com/tester/status/1790000000000000010');
    await page.waitForSelector('[data-act="save-all"]:not([disabled])');
    assert(/Save all 2 images/.test(await page.textContent('[data-act="save-all"]')), 'save-all skips the failed image');
    assert(/One image couldn’t be loaded/.test(await page.textContent('[data-save-all-note]')), 'failed-image note');
    console.log('ok save all with a failed image');

    // ── A GIF post with images shows both ──
    api.fx = (id) => ({ status: 200, body: fxPost(id, [{ type: 'gif', url: VIDEO_URL, width: 320, height: 180 }].concat(pics(['PicF', 'PicG']))) });
    await submit('https://x.com/tester/status/1790000000000000011');
    await waitStatus(/Found a GIF and 2 images/);
    assert((await page.$$('.media')).length === 3, 'gif and both images shown');
    await page.waitForSelector('[data-act="save-all"]:not([disabled])');
    assert(/Save all 2 images/.test(await page.textContent('[data-act="save-all"]')), 'save-all counts only images');
    console.log('ok mixed post');

    // ── Text-only post ──
    api.fx = (id) => ({ status: 200, body: fxPost(id, []) });
    await submit('https://x.com/tester/status/1790000000000000005');
    await waitStatus(/no GIF, video or image/);
    console.log('ok no media');

    // ── Android share target ──
    api.fx = (id) => ({ status: 200, body: fxGif(id) });
    await open('&text=' + encodeURIComponent('Check this out https://x.com/tester/status/1790000000000000007?s=46'));
    await waitStatus(/Found a GIF/);
    assert(await page.inputValue('#url') === 'https://x.com/tester/status/1790000000000000007?s=46', 'share text put into the box');
    assert(!/text=/.test(page.url()), 'share params cleared from the address');
    console.log('ok share target');

    const real = t.errors.filter((e) => !/Failed to load resource/i.test(e));
    assert(real.length === 0, 'page errors: ' + real.join(' | '));
  } finally {
    await t.browser.close();
  }

  // ── Save-by-hand steps per device ──
  const devices = [
    ['ios', /Download Linked File/, null],
    ['iosChrome', /Download Linked File/, /open GIF Grab in Safari/],
    ['android', /Download link/, null],
  ];
  for (const [ua, want, extra] of devices) {
    const d = await launch({ ua });
    try {
      await d.open();
      await d.submit('https://x.com/tester/status/1790000000000000001');
      await d.waitStatus(/Found a GIF/);
      await d.page.click('details.guide > summary');
      const g = await d.page.textContent('details.guide ol');
      assert(want.test(g), `${ua} steps: ${g}`);
      const all = await d.page.textContent('details.guide');
      assert(extra ? extra.test(all) : !/open GIF Grab in Safari/.test(all), `${ua} Safari hint`);
      await d.noHScroll();
      await d.shot('guide-' + ua);
      console.log('ok steps', ua);
    } finally {
      await d.browser.close();
    }
  }
  // ── Save all on a phone: one share sheet with every image ──
  {
    const d = await launch({ ua: 'ios' });
    try {
      await d.ctx.addInitScript(() => {
        window.__shared = null;
        navigator.canShare = (data) => !!(data && data.files && data.files.length);
        navigator.share = async (data) => { window.__shared = data.files.map((f) => f.name + ':' + f.type + ':' + f.size); };
      });
      d.api.fx = (id) => ({ status: 200, body: fxPost(id, ['PicH', 'PicI', 'PicJ', 'PicK'].map((n) => ({ type: 'photo', url: `https://pbs.twimg.com/media/${n}.jpg`, width: 1, height: 1 }))) });
      await d.open();
      await d.submit('https://x.com/tester/status/1790000000000000012');
      await d.page.waitForSelector('[data-act="save-all"]:not([disabled])');
      let downloaded = false;
      d.page.on('download', () => { downloaded = true; });
      await d.page.click('[data-act="save-all"]');
      await d.page.waitForFunction(() => window.__shared, null, { timeout: 5000 });
      const shared = await d.ev(() => window.__shared);
      assert(shared.length === 4 && shared.every((s, i) => s === `tester-1790000000000000012-${i + 1}.png:image/png:70`), 'shared files ' + JSON.stringify(shared));
      assert(!downloaded, 'no zip on a phone that can share');
      console.log('ok save all (share sheet)');
    } finally {
      await d.browser.close();
    }
  }
  console.log('PASS smoke');
})().catch((e) => { console.error(e); process.exit(1); });
