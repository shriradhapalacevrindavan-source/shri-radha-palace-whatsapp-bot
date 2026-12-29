# Cloudflare deploy package — Shri Radha Palace WhatsApp DM Bot

Runs the bot 24/7 on **Cloudflare Containers** (Docker image) behind a
Worker. A cron ping every 5 minutes keeps the container awake. WhatsApp
auth/session files are backed up to Durable Object storage (container disk
is ephemeral) and restored on boot.

Requirements:
- Cloudflare account on the **Workers Paid** plan (Containers requirement).
- A Git repository (GitHub/GitLab) for Workers Builds, **or** Docker on the
  machine running `wrangler deploy`. Workers Builds can build the
  Dockerfile in Cloudflare's environment, no local Docker needed.

## Deploy via Workers Builds (browser, recommended here)

1. Push this whole `whatsapp-dm-bot/` folder to a private Git repo.
2. Cloudflare dashboard → **Workers & Pages → Create → Import a repository**
   (or open the Worker → Settings → Builds → Connect).
3. Root directory: `cloudflare` — wait, the Dockerfile is one level up, so
   set root directory to the repo root and deploy command to:
   `cd cloudflare && npm ci && npx wrangler deploy`
   Keep `wrangler.jsonc` + `Dockerfile` under the build root.
4. First deploy creates `https://shri-radha-palace-whatsapp-bot.<subdomain>.workers.dev`.
5. Set secrets (dashboard → Worker → Settings → Variables and secrets, or CLI):
   - `ADMIN_TOKEN` — long random string (protects QR page + state sync)
   - `ASIATECH_USERNAME`, `ASIATECH_PASSWORD` — only for live bookings
6. Set var `WORKER_URL` to the workers.dev URL from step 4 and redeploy.
   (Needed so the container can back up its WhatsApp session.)
7. Open `https://<worker-url>/?token=<ADMIN_TOKEN>` — live QR + pairing code
   page, auto-refreshing. Link bot number **+91 8179036023** from there:
   WhatsApp → Settings → Linked devices → Link a device.
8. Staff (Lokesh) DM the bot number `START`, then send a booking in the set
   format. Approver replies `APPROVE <id>`.

## Deploy from a machine with Docker

```bash
cd cloudflare
npm ci
npx wrangler login
npx wrangler secret put ADMIN_TOKEN
npx wrangler deploy
# then set WORKER_URL var to the deployed URL and deploy again
```

## Safety

- `BOOKING_EXECUTION=dry-run` by default: no AsiaTech booking is created
  until it is changed to `live` and AsiaTech credentials are set.
- Never share the `?token=` QR page link; it can link a device to the bot
  number. Rotate `ADMIN_TOKEN` if it leaks.
- Unofficial WhatsApp client: the bot number can be restricted/banned.
  Dedicated number only, staff DMs only, no bulk messages.
