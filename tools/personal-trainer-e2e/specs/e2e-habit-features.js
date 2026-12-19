// Habit features: the weekly headline and week streak, minimum days, the ramp-in,
// planned days with calendar export, logged activities and the reminders card.
const { chromium } = require('playwright');

const BASE = 'http://localhost:4001/personal-trainer/';
const SHOTS = process.env.SHOTS_DIR;
const DAY = 86400000;

(async () => {
    const browser = await chromium.launch();
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    let lastNav = Date.now();
    page.on('framenavigated', (f) => { if (f === page.mainFrame()) lastNav = Date.now(); });
    const settle = async (quietMs = 1200, timeout = 20000) => {
        const t0 = Date.now();
        while (Date.now() - t0 < timeout) { if (Date.now() - lastNav > quietMs) return; await page.waitForTimeout(150); }
    };
    const assert = (cond, msg) => { if (!cond) throw new Error('ASSERT FAILED: ' + msg); };
    const shot = (name) => SHOTS && page.screenshot({ path: `${SHOTS}/habit-${name}.png` });
    const active = () => page.evaluate(() => document.querySelector('.screen.active').id);

    await page.goto(BASE);
    await settle();
    if (await active() === 'setup') await page.click('#setup-go');
    await settle();

    // 1. A brand-new user is in a pending ramp-in, told so on Today.
    const fresh = await page.evaluate(() => ({ ramp: rampState(), note: document.getElementById('ramp-note').hidden ? '' : document.getElementById('ramp-note').textContent }));
    assert(fresh.ramp && fresh.ramp.pending, 'new user has a pending ramp-in');
    assert(fresh.note.includes('ramp in gently'), 'ramp note shown, got ' + fresh.note);
    await shot('1-today-new');

    // 2. Three weeks that met a 3× goal plus one session this week: a 3-week streak,
    //    "1 of 3" in the ring, and the streak stat counting weeks.
    await page.evaluate((DAY) => {
        const mon = weekStartTs();
        state.history = [];
        [3, 2, 1].forEach((n) => [0, 2, 4].forEach((d) => state.history.push({ ts: mon - n * 7 * DAY + d * DAY + 9 * 3600000, mins: 20, count: 8, rounds: 1, fb: 'right', type: 'core', level: 'Intermediate' })));
        state.history.push({ ts: mon + 9 * 3600000, mins: 20, count: 8, rounds: 1, fb: 'right', type: 'core', level: 'Intermediate' });
        state.history.sort((a, b) => a.ts - b.ts);
        state.activities = [];
        state.rampStartTs = 0;
        saveState(); renderHome();
    }, DAY);
    const week = await page.evaluate(() => ({
        streak: document.getElementById('stat-streak').textContent,
        done: document.getElementById('week-done').textContent,
        segs: document.querySelectorAll('#week-ring-segs .wr-seg').length,
        lit: document.querySelectorAll('#week-ring-segs .wr-seg.done').length,
        label: document.getElementById('week-ring').getAttribute('aria-label')
    }));
    // This week's Monday session may be in the future on a Monday morning; count what rendered.
    assert(week.streak === '3', '3-week streak, got ' + week.streak);
    assert(week.segs === 3 && Number(week.done) === week.lit, 'ring has 3 arcs, lit to match, got ' + JSON.stringify(week));
    assert(/sessions this week/.test(week.label), 'ring has an accessible label');
    await shot('2-today-streak');

    // 3. Logging a ride from Today counts toward the week but not toward workouts.
    const before = await page.evaluate(() => ({ week: workoutsThisWeek(), workouts: state.history.length }));
    await page.click('#btn-log-activity');
    await page.waitForSelector('#activity-modal.open');
    await page.fill('#activity-mins', '45');
    await page.click('#btn-save-activity');
    await page.waitForTimeout(200);
    const after = await page.evaluate(() => ({ week: workoutsThisWeek(), workouts: state.history.length, acts: state.activities.length, open: document.getElementById('activity-modal').classList.contains('open') }));
    assert(after.week === before.week + 1 && after.workouts === before.workouts && after.acts === 1 && !after.open, 'ride counted toward the week only: ' + JSON.stringify(after));

    // 4. History lists the ride with a remove button.
    await page.click('#tabbar .tab[data-tab="progress"]');
    await page.waitForTimeout(150);
    await page.click('#nav-history');
    assert((await page.textContent('#history-list')).includes('Bike ride'), 'ride in history');
    page.once('dialog', (d) => d.accept());
    await page.click('[data-del-activity]');
    await page.waitForTimeout(150);
    assert(await page.evaluate(() => state.activities.length) === 0, 'ride removed');
    await page.click('#history [data-back]');
    await page.click('#tabbar .tab[data-tab="home"]');
    await page.waitForTimeout(150);

    // 5. Minimum day: about five minutes, mobility only, and no score change.
    await page.click('#btn-minimum');
    assert(await active() === 'preview', 'minimum day opens the preview');
    const mins = await page.evaluate(() => currentWorkout.totalSecs / 60);
    assert(mins >= 4 && mins <= 7, 'minimum day ~5 min, got ' + mins);
    const progBefore = await page.evaluate(() => JSON.stringify(state.prog));
    await page.click('#btn-start');
    await page.waitForSelector('#player.active');
    for (let i = 0; i < 60 && (await active()) === 'player'; i++) { await page.click('#btn-skip'); await page.waitForTimeout(40); }
    assert(await active() === 'complete', 'minimum day completes');
    await page.click('[data-fb="easy"]');
    await settle();
    assert(await page.evaluate(() => JSON.stringify(state.prog)) === progBefore, 'minimum day moves no score');
    assert(await page.evaluate(() => state.history[state.history.length - 1].type) === 'minimum', 'logged as a minimum day');

    // 6. Back after a long break: the ramp-in caps a 40-minute pick and gentles the twist.
    const ramp = await page.evaluate((DAY) => {
        state.history.forEach((h) => { h.ts -= 40 * DAY; });
        state.duration = 40; saveState();
        const r = rampState();
        const w = generateWorkout();
        return { pending: r && r.pending, mins: w.totalSecs / 60, rounds: w.rounds, twist: w.twist, capped: w.ramp && w.ramp.capped };
    }, DAY);
    assert(ramp.pending && ramp.capped && ramp.rounds === 1 && ramp.mins < 18, 'ramp caps the session: ' + JSON.stringify(ramp));
    assert(!ramp.twist.doseMult && !ramp.twist.restDelta && !ramp.twist.finisher, 'ramp keeps to gentle twists');

    // 7. Planned days in Settings: toggles, hint, calendar file and the reminders card.
    await page.click('#tabbar .tab[data-tab="setup"]');
    await page.waitForTimeout(150);
    for (const d of ['0', '2', '4']) await page.click(`#plan-days .choice[data-d="${d}"]`);
    await page.fill('#plan-time', '18:30');
    await page.dispatchEvent('#plan-time', 'change');
    const plan = await page.evaluate(() => ({ days: state.plan.days.join(), time: state.plan.time, hint: document.getElementById('plan-hint').textContent, pressed: document.querySelector('#plan-days [data-d="2"]').getAttribute('aria-pressed') }));
    assert(plan.days === '0,2,4' && plan.time === '18:30' && plan.pressed === 'true', 'plan saved: ' + JSON.stringify(plan));
    assert(plan.hint.startsWith('Mon, Wed, Fri'), 'plan hint, got ' + plan.hint);
    const [download] = await Promise.all([page.waitForEvent('download'), page.click('#btn-plan-ics')]);
    const ics = require('fs').readFileSync(await download.path(), 'utf8');
    assert(/RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR/.test(ics) && /DTSTART:\d{8}T183000\r\n/.test(ics), 'calendar file repeats on the planned days');
    const push = await page.textContent('#push-status');
    assert(push.length > 10, 'reminders card explains its state, got ' + push);
    await shot('3-settings-plan');

    if (errors.length) assert(false, 'page errors: ' + errors.join(' | '));
    console.log('ALL CHECKS PASSED');
    await browser.close();
})().catch((e) => { console.error(e.message || e); process.exit(1); });
