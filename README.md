# Shri Radha Palace — WhatsApp 1:1 DM Booking Bot

Unofficial linked-device bot (Baileys). Staff DM a **dedicated bot number**
1:1 — no WhatsApp group is needed. Only allow-listed staff numbers get a
reply; everyone else is silently ignored. Group messages are ignored.

> Risk: this is not an official WhatsApp API. WhatsApp can restrict or ban
> the linked number. Use a dedicated number you can afford to lose — never a
> personal number or the hotel's main number. The bot only replies to staff
> DMs (plus an approval notice to the configured approver); never use it for
> bulk or marketing messages.

## Flow

1. Staff sends the booking in Shri's set format (send `FORMAT` to get it).
2. Missing fields: bot asks only for those fields. Nothing is assumed.
   Fixed and never asked: Walk-in source, EP, GST-inclusive price,
   Bank Transfer, empty special requests.
3. Complete request → approver gets a DM summary, replies `APPROVE <id>`
   or `REJECT <id>`. Staff can check with `STATUS`.
4. Approved → `asiatech_client.py create-booking --format-stdin` runs.
   Default is **dry-run** (no booking created). Live creation needs
   `BOOKING_EXECUTION=live` plus `ASIATECH_USERNAME` / `ASIATECH_PASSWORD`
   in the environment.

## Setup

```bash
cd whatsapp-dm-bot
npm install
# config: staff allowlist + approver (Shri) numbers
mkdir -p ../../hidden_files/whatsapp-dm-bot-state
cp config.example.json ../../hidden_files/whatsapp-dm-bot-state/config.json
# edit config.json with real numbers
npm start
# scan the QR with the DEDICATED bot number:
# WhatsApp > Linked devices > Link a device
```

First-time checks:

- Approver and each staff member DM `START` to the bot number once.
- A non-allowlisted number should get no reply.
- Send a test booking; it should stay pending until `APPROVE <id>`, then
  report dry-run (no AsiaTech booking created) until live mode is enabled.

CLI approval fallback:

```bash
node src/approve.mjs list
node src/approve.mjs approve BKXXXX
```

## State & secrets

Runtime state (auth session, pending requests, audit log, config) lives
outside this folder in `hidden_files/whatsapp-dm-bot-state/` — treat the
auth folder like a password; anyone with it can act as the bot number.
AsiaTech credentials come only from environment variables, never from files
in this repo.

## Tests

```bash
npm test
```
