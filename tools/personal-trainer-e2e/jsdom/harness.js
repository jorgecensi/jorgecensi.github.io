// jsdom harness for personal-trainer/index.html (no real browser available here).
const fs = require('fs');
const { JSDOM, VirtualConsole } = require('jsdom');
const FILE = process.env.PT_FILE || require('path').resolve(__dirname, '../../../personal-trainer/index.html');

function boot(savedState, opts = {}) {
    let html = fs.readFileSync(FILE, 'utf8').replace(/^---[\s\S]*?---\n/, '');
    const errors = [];
    const vc = new VirtualConsole();
    vc.on('jsdomError', (e) => errors.push(String(e && (e.detail || e.message || e))));
    vc.on('error', (e) => errors.push(String(e)));
    const dom = new JSDOM(html, {
        url: 'https://jorgecensi.com/personal-trainer/',
        runScripts: 'dangerously',
        pretendToBeVisual: true,
        virtualConsole: vc,
        beforeParse(w) {
            if (savedState) w.localStorage.setItem('pt-state-v1', JSON.stringify(savedState));
            w.sessionStorage.setItem('pt-splash-seen', '1');
            w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
            w.confirm = () => true;
            w.alert = () => {};
            w.scrollTo = () => {};
            w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => ({ width: 0 })), set: (t, k, v) => { t[k] = v; return true; } });
            w.requestAnimationFrame = (f) => setTimeout(() => f(Date.now()), 16);
            if (opts.now) {
                const RealDate = w.Date;
                const fixed = opts.now;
                class FakeDate extends RealDate {
                    constructor(...a) { if (a.length) super(...a); else super(fixed); }
                    static now() { return fixed; }
                }
                w.Date = FakeDate;
            }
        }
    });
    const w = dom.window;
    return { dom, w, errors, ev: (code) => w.eval(code), $: (sel) => w.document.querySelector(sel) };
}
module.exports = { boot };
