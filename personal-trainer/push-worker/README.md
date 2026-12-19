# Personal Trainer reminders (Cloudflare Worker)

GitHub Pages can't send Web Push, so this small Worker does it for the Personal
Trainer app. It is **not** part of the Jekyll site (`_config.yml` excludes this
folder) and has no npm dependencies.

What it does:

- `GET /vapid-public-key` gives the app the key it subscribes with.
- `POST /subscribe` stores a subscription with the plan (days 0 = Monday … 6 = Sunday,
  `HH:MM`), time zone, weekly goal, this week's count and the last day trained. The app
  calls it when reminders are turned on and again whenever one of those changes.
- `POST /unsubscribe` forgets a subscription. `POST /test` sends one test reminder
  (at most once a minute).
- A cron every 15 minutes sends a reminder at the planned time on planned days (up to
  30 minutes late, never twice a day, not if already trained that day), and at most one
  nudge a week at 6 pm local on Thursday–Saturday when the sessions still to do are at
  least as many as the days left after today.

Writes are accepted only from `ALLOWED_ORIGINS`, and endpoints only on the browser push
services (Google, Mozilla, Apple, Microsoft), so it can't be used to POST elsewhere.
A subscription the push service reports gone (404/410) is deleted.

## One-time setup

Needs Node 18+ and a Cloudflare login (`npx wrangler login`). From this folder:

1. Create the KV namespace and paste its id into `wrangler.toml`:
   `npx wrangler kv namespace create SUBS`
2. Make a VAPID key pair: `node scripts/gen-vapid.mjs`
3. Store both values as secrets (paste each when asked):
   `npx wrangler secret put VAPID_PUBLIC_KEY` and `npx wrangler secret put VAPID_PRIVATE_KEY`
4. Deploy: `npx wrangler deploy`. This creates the custom domain
   `pt-push.jorgecensi.com` on the jorgecensi.com zone and the 15-minute cron.
5. Check it: `curl https://pt-push.jorgecensi.com/vapid-public-key` should print the
   public key.

The app's `PUSH_SERVER` constant (in `personal-trainer/index.html`) points at
`https://pt-push.jorgecensi.com`. To try another deployment from one device, set
`localStorage['pt-push-server']` to a JSON string URL. Never change the VAPID keys
after people subscribe: every existing subscription is tied to the public key.

Free-plan fit: one KV list and one read per subscription every 15 minutes, and a write
only when something is sent or the app syncs.

## Tests

`npm test` (plain `node --test`, no install). It checks the encryption against the RFC
8291 test vector, verifies the VAPID signature, and runs the reminder rules, the cron
and the HTTP handlers against an in-memory KV and a fake push service.

## Platform notes

- iPhone/iPad: Web Push works only for the app added to the Home Screen, on iOS 16.4 or
  later. The app says so in Settings when it can't subscribe.
- Android Chrome and desktop browsers work from the browser or the installed app.
