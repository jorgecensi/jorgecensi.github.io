# Browserless smoke checks (jsdom)

For containers where Playwright's Chromium isn't available (no `/opt/pw-browsers`
build, and browser downloads blocked). `harness.js` loads `personal-trainer/index.html`
into jsdom with the inline script running, a fixed clock if you want one, and stubs for
canvas, `matchMedia`, `confirm`/`alert`. `boot(state, { now })` returns `{ w, ev, $, errors }`;
`ev('expr')` evaluates in the page's global scope, so `state`, `renderHome()` and the
other top-level names are reachable.

```sh
cd tools/personal-trainer-e2e/jsdom
npm install        # jsdom only
node habit-smoke.js
```

It is not a substitute for the Playwright specs: there is no layout, no service worker
and no real navigation. Use it to catch script errors, state migration bugs and logic
regressions, then run `../run.sh` wherever Chromium exists.
