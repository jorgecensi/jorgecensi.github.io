const { boot } = require('./harness');
let fails = 0;
const assert = (c, m) => { if (!c) { console.error('FAIL:', m); fails++; } else console.log('ok  ', m); };
const DAY = 86400000;
// Fixed "now": Thu 17 Dec 2026 10:00 UTC (jsdom runs in the container's zone).
const NOW = Date.UTC(2026, 11, 17, 10, 0, 0);
const wk = (n, dayOffset, h = 9) => NOW - n * 7 * DAY + dayOffset * DAY; // n weeks back

// An existing user from before this change: old state shape, 3 workouts in each of the
// last 3 full weeks, 1 this week (Mon), last workout recent.
const mon = (n) => { const d = new Date(NOW); d.setUTCHours(9,0,0,0); d.setUTCDate(d.getUTCDate() - ((d.getUTCDay()+6)%7) - 7*n); return d.getTime(); };
const history = [];
for (const n of [3, 2, 1]) for (const off of [0, 2, 4]) history.push({ ts: mon(n) + off * DAY, mins: 20, count: 8, rounds: 1, fb: 'right', type: 'core', level: 'Intermediate' });
history.push({ ts: mon(0), mins: 20, count: 8, rounds: 1, fb: 'right', type: 'core', level: 'Intermediate' });
const old = { setupDone: true, level: 'intermediate', duration: 25, prog: { core: 40, pilates: 40, mobility: 10 }, history, streak: 1, bestStreak: 3, weeklyGoal: 3, achievements: {}, records: {}, links: {}, frozenDates: [] };

let b = boot(old, { now: NOW });
assert(b.errors.length === 0, 'old-shape state boots ' + b.errors.join('|'));
assert(Array.isArray(b.ev('state.activities')) && b.ev('state.plan.time') === '07:00', 'migration backfills activities and plan');
assert(b.ev('weekStreak()') === 3, 'week streak = 3 (3 full weeks met, this week 1 of 3), got ' + b.ev('weekStreak()'));
assert(b.$('#stat-streak').textContent === '3', 'stat shows 3 weeks');
assert(b.ev('rampState()') === null, 'no ramp for a recent regular user');
assert(b.$('#ramp-note').hidden, 'ramp note hidden');
console.log('  hero:', b.$('#week-hero-title').textContent, '|', b.$('#week-hero-sub').textContent, '|', b.$('#week-ring').getAttribute('aria-label'));
assert(b.$('#week-hero-sub').textContent.includes('keeps your'), 'streak-at-risk wording');
assert(b.$('#week-ring-segs').children.length === 3 && b.$('#week-ring-segs .done') && b.$$ === undefined, 'ring has 3 segs, 1 done');

// Log a ride: counts toward week.
b.ev(`logActivity('ride', 45, 0)`); b.ev('renderHome()');
assert(b.ev('workoutsThisWeek()') === 2, 'ride counts toward week');
assert(b.ev('state.history.length') === history.length, 'ride does not enter history');
b.ev(`logActivity('walk', 30, 1)`); b.ev('renderHome()');
assert(b.ev('workoutsThisWeek()') === 3 && b.ev('weekStreak()') === 4, 'week met -> 4-week streak');
console.log('  hero:', b.$('#week-hero-title').textContent, '|', b.$('#week-hero-sub').textContent);
b.ev('renderHistory()');
const hist = b.$('#history-list').textContent.replace(/\s+/g, ' ');
assert(hist.includes('Bike ride') && hist.includes('Walk') && hist.includes('Best streak 4 weeks'), 'history shows activities + best week streak');
// delete the walk
const del = b.w.document.querySelector('[data-del-activity]');
del.click();
assert(b.ev('state.activities.length') === 1, 'activity removed from history');

// Normal workout: no ramp, regular durations
let w = b.ev('generateWorkout()');
assert(!w.ramp && w.totalSecs > 18 * 60, 'regular workout ~25 min, got ' + Math.round(w.totalSecs/60));

// Minimum day
b.ev('currentWorkout = generateMinimumWorkout()');
const mins = b.ev('currentWorkout.totalSecs') / 60;
assert(mins >= 4 && mins <= 7, 'minimum ~5 min, got ' + mins.toFixed(1));
assert(b.ev('currentWorkout.items.every(i => i.kind!=="work" || i.ex.disc==="mobility" || i.ex.disc==="cooldown")'), 'minimum is mobility + cooldown only');
b.ev('renderPreview()');
assert(!b.$('#preview-list').textContent.includes('Warm-up'), 'preview skips empty warm-up');
assert(b.$('#preview-list').textContent.includes('won’t change your scores'), 'preview says no score change');
const progBefore = b.ev('JSON.stringify(state.prog)');
b.ev('player.startedAt = Date.now() - 300000; finishWorkout()');
console.log('  motivate:', b.$('#complete-motivate').textContent);
b.$('#complete [data-fb="easy"]').click();
assert(b.ev('JSON.stringify(state.prog)') === progBefore, 'minimum day moves no score');
assert(b.ev('state.history[state.history.length-1].type') === 'minimum', 'minimum logged in history');
assert(b.errors.length === 0, 'no errors ' + b.errors.join('|'));

// Plan + ICS
b.ev(`state.plan = { days: [0, 2, 4], time: '18:30' }`);
const ics = b.ev('buildPlanIcs()');
assert(/RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR/.test(ics) && /DTSTART:20261218T183000/.test(ics), 'ics weekly rule, next = Fri 18 Dec 18:30');
assert(ics.includes('\r\n') && /DURATION:PT25M/.test(ics), 'ics CRLF + duration');
console.log(ics.split('\r\n').slice(5, 12).join('\n'));
assert(b.ev('nextPlannedLabel()').startsWith('tomorrow'), 'next planned: tomorrow, got ' + b.ev('nextPlannedLabel()'));
b.ev('renderSettings()');
assert(b.$('#plan-hint').textContent.startsWith('Mon, Wed, Fri at'), 'plan hint: ' + b.$('#plan-hint').textContent);
console.log('  push:', b.$('#push-status').textContent);
b.$('#plan-days .choice[data-d="3"]').click();
assert(b.ev('state.plan.days.join()') === '0,2,3,4', 'tapping Thu adds it');
b.ev('renderHome()');
console.log('  greet:', b.$('#hero-greet').textContent, '|', b.$('#hero-sub').textContent);
assert(b.$('#hero-greet').textContent.includes('planned day') || b.ev('hasWorkedOutToday()'), 'planned day greeting (unless trained today)');

// ---- Long break -> ramp-in ----
const breakState = JSON.parse(JSON.stringify(old));
breakState.history = history.map(h => Object.assign({}, h, { ts: h.ts - 40 * DAY }));
b = boot(breakState, { now: NOW });
let r = b.ev('rampState()');
assert(r && r.pending, 'ramp pending after 40-day break');
assert(!b.$('#ramp-note').hidden && b.$('#ramp-note').textContent.includes('Welcome back'), 'welcome-back ramp note');
assert(b.ev('weekStreak()') === 0, 'streak 0 after break');
b.ev('state.duration = 40');
w = b.ev('currentWorkout = generateWorkout()');
assert(w.ramp && w.ramp.capped && w.rounds === 1 && w.totalSecs < 18 * 60, 'ramp caps a 40-min pick to ~15, got ' + Math.round(w.totalSecs/60));
assert(Math.abs(w.doseMult - (w.twist.doseMult || 1) * 0.85) < 1e-9 && !w.twist.restDelta && !w.twist.finisher && !w.twist.doseMult, 'ramp twist gentle, dose x0.85: ' + w.twist.id);
const coreBefore = b.ev('state.prog.core');
b.ev('player.startedAt = Date.now() - 900000; finishWorkout()');
b.$('#complete [data-fb="easy"]').click();
assert(b.ev('state.prog.core') === coreBefore + 4, 'ramp: too easy = +4');
assert(b.ev('state.rampStartTs') === NOW, 'ramp starts on first workout back');
r = b.ev('rampState()');
assert(r && !r.pending && r.day === 1 && r.cap === 15, 'ramp active day 1');
assert(b.ev('rampState(Date.now() + 8*86400000).cap') === 25, 'week two cap 25');
assert(b.ev('rampState(Date.now() + 15*86400000)') === null, 'ramp over after 14 days');
// skip
b.ev('skipRamp()');
assert(b.ev('rampState()') === null, 'ramp skipped');
assert(b.errors.length === 0, 'no errors ' + b.errors.join('|'));

// ---- Brand new user, first workout -> full e2e-ish flow through DOM ----
b = boot(null, { now: NOW });
b.$('#setup-go').click();
b.$('#btn-generate').click();
assert(b.$('#preview').classList.contains('active'), 'preview');
assert(b.$('#preview-list').textContent.includes('Ramp-in day 1'), 'preview names the ramp');
b.$('#btn-start').click();
for (let i = 0; i < 200 && b.$('#player').classList.contains('active'); i++) b.$('#btn-skip').click();
assert(b.$('#complete').classList.contains('active'), 'complete');
b.$('#complete [data-fb="right"]').click();
assert(b.$('#stat-workouts').textContent === '1' && b.$('#stat-streak').textContent === '0' && b.$('#week-done').textContent === '1', 'after first workout: 1 workout, 0-week streak, ring 1');
assert(b.errors.length === 0, 'no errors ' + b.errors.join('|'));

console.log(fails ? `${fails} FAILED` : 'ALL OK');
process.exitCode = fails ? 1 : 0;
