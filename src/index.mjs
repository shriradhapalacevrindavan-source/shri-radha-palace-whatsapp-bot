// Shri Radha Palace — 1:1 WhatsApp DM booking bot (unofficial linked-device).
//
// Safety rules built in:
// - Dedicated bot number only. Never link a personal / main hotel number.
// - DM only: group messages are ignored. No group is needed.
// - Allowlist only: non-staff senders get NO reply at all.
// - Bot only replies; it never starts a conversation, except the approval
//   notice to a configured approver (who should DM "START" once at setup).
// - Booking creation needs approver approval (APPROVE <id>) and runs in
//   AsiaTech dry-run unless BOOKING_EXECUTION=live + credentials are set.

import makeWASocket, {
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import qrcode from "qrcode-terminal";
import QRCode from "qrcode";
import { HttpsProxyAgent } from "https-proxy-agent";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import {
  FORMAT_TEMPLATE,
  bookingSummary,
  extractText,
  findPerson,
  isDmJid,
  isGroupJid,
  missingFields,
  normalizePhone,
  parseBooking,
  senderPhone,
} from "./core.mjs";
import { AUTH_DIR, STATE_DIR, audit, loadConfig, loadState, saveState } from "./state.mjs";
import { executionMode, runCreateBooking } from "./booking.mjs";
import { runtime, startHttpServer } from "./http.mjs";
import { backupState, cloudSyncEnabled, restoreState } from "./cloudsync.mjs";

const config = loadConfig();
let state = loadState();
let sock = null;
const rateLimit = new Map(); // phone -> [timestamps]

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

function nextRequestId() {
  return `BK${Date.now().toString(36).toUpperCase()}`;
}

async function send(jid, text) {
  if (!sock) return;
  await sock.sendMessage(jid, { text });
}

function rateLimited(phone) {
  const now = Date.now();
  const hits = (rateLimit.get(phone) ?? []).filter((t) => now - t < 60_000);
  hits.push(now);
  rateLimit.set(phone, hits);
  return hits.length > 20;
}

async function notifyApprovers(request) {
  const text =
    `Booking approval chahiye — ${request.id}\n` +
    `Staff: ${request.staffName} (+${request.staffPhone})\n\n` +
    `${bookingSummary(request.fields)}\n\n` +
    `Approve: APPROVE ${request.id}\nReject: REJECT ${request.id}`;
  for (const approver of config.approvers) {
    await send(`${normalizePhone(approver.number)}@s.whatsapp.net`, text);
  }
}

async function executeApproved() {
  state = loadState(); // pick up CLI approvals too
  for (const request of state.requests) {
    if (request.status !== "approved") continue;
    request.status = "executing";
    saveState(state);
    const result = await runCreateBooking(request.fields);
    request.status = result.ok ? (result.mode === "live" ? "created" : "dry-run-ok") : "failed";
    request.result = result.output;
    request.executedAt = new Date().toISOString();
    saveState(state);
    audit({ type: "booking-executed", id: request.id, mode: result.mode, ok: result.ok });
    const staffJid = `${request.staffPhone}@s.whatsapp.net`;
    if (result.mode === "live" && result.ok) {
      await send(staffJid, `Booking ban gayi ✅ (${request.id})\n\n${result.output}`);
    } else if (result.mode === "dry-run" && result.ok) {
      await send(
        staffJid,
        `Booking approved hai (${request.id}), lekin bot abhi DRY-RUN mode mein hai — AsiaTech mein booking create nahi hui. Shri ko live mode on karna hoga.`,
      );
    } else {
      await send(staffJid, `Booking fail ho gayi ❌ (${request.id}). Shri ko batao.\n\n${result.output}`);
    }
  }
}

async function handleMessage(msg) {
  const key = msg.key ?? {};
  const jid = key.remoteJid ?? "";
  if (key.fromMe) return;
  if (isGroupJid(jid) || !isDmJid(jid)) return; // 1:1 DM only, no groups
  if (key.id && state.seenMessageIds.includes(key.id)) return;
  if (key.id) {
    state.seenMessageIds.push(key.id);
    saveState(state);
  }

  const phone = senderPhone(key);
  const staff = findPerson(config.staff, phone);
  const approver = findPerson(config.approvers, phone);
  if (!staff && !approver) return; // allowlist: silent ignore, never reply
  if (rateLimited(phone)) return;

  const text = extractText(msg);
  if (!text) return;
  const upper = text.toUpperCase().trim();
  audit({ type: "dm", from: phone, staff: staff?.name ?? null, approver: approver?.name ?? null, chars: text.length });

  // Approver commands
  const approveMatch = upper.match(/^(APPROVE|REJECT)\s+(\S+)$/);
  if (approveMatch) {
    if (!approver) {
      await send(jid, "Ye command sirf approver ke liye hai.");
      return;
    }
    const [, action, id] = approveMatch;
    state = loadState();
    const request = state.requests.find((r) => r.id === id.toUpperCase());
    if (!request || request.status !== "pending") {
      await send(jid, `${id} pending nahi mila.`);
      return;
    }
    request.status = action === "APPROVE" ? "approved" : "rejected";
    request.decidedBy = approver.name;
    request.decidedAt = new Date().toISOString();
    saveState(state);
    audit({ type: "decision", id: request.id, action, by: approver.name });
    await send(jid, `${request.id} ${action === "APPROVE" ? "approved ✅" : "rejected ❌"}`);
    if (action === "REJECT") {
      await send(`${request.staffPhone}@s.whatsapp.net`, `Booking request ${request.id} reject ho gayi. Shri se baat karo.`);
    } else {
      await executeApproved();
    }
    return;
  }

  if (["HI", "HELLO", "START", "HELP", "FORMAT"].includes(upper)) {
    await send(jid, `Namaste ${staff?.name ?? approver?.name ?? ""} 🙏\n\n${FORMAT_TEMPLATE}`);
    return;
  }

  if (upper === "CANCEL DRAFT") {
    delete state.drafts[phone];
    saveState(state);
    await send(jid, "Draft cancel kar diya.");
    return;
  }

  if (upper.startsWith("STATUS")) {
    const id = upper.split(/\s+/)[1];
    const mine = state.requests.filter((r) => r.staffPhone === phone);
    const shown = id ? mine.filter((r) => r.id === id) : mine.slice(-5);
    await send(
      jid,
      shown.length
        ? shown.map((r) => `${r.id}: ${r.status} — ${r.fields["Guest Name"]}, ${r.fields["Check-in"]}`).join("\n")
        : "Koi booking request nahi mili.",
    );
    return;
  }

  if (!staff) {
    await send(jid, "Booking sirf allow-listed staff bhej sakte hain.");
    return;
  }

  const { fields, matched } = parseBooking(text);
  const draft = state.drafts[phone]?.fields ?? {};
  if (matched === 0 && Object.keys(draft).length === 0) {
    await send(jid, FORMAT_TEMPLATE);
    return;
  }
  const merged = { ...draft, ...fields };
  const missing = missingFields(merged);
  if (missing.length > 0) {
    state.drafts[phone] = { fields: merged, updatedAt: new Date().toISOString() };
    saveState(state);
    // Ask only for the missing fields. Never assume a value.
    await send(jid, `Ye fields missing hain, sirf ye bhej do:\n\n${missing.map((f) => `${f}:`).join("\n")}`);
    return;
  }

  delete state.drafts[phone];
  const request = {
    id: nextRequestId(),
    staffName: staff.name,
    staffPhone: phone,
    fields: merged,
    status: config.requireApproval ? "pending" : "approved",
    createdAt: new Date().toISOString(),
  };
  state.requests.push(request);
  saveState(state);
  audit({ type: "booking-request", id: request.id, staff: staff.name, guest: merged["Guest Name"] });

  if (config.requireApproval && config.approvers.length === 0) {
    await send(
      jid,
      `Booking request mil gayi (${request.id}) aur pending hai.\n\n${bookingSummary(merged)}\n\nNote: approver configure nahi hai, isliye booking abhi create nahi hogi. Shri ko batao.`,
    );
    return;
  }
  await send(jid, `Booking request mil gayi (${request.id}). Approval ke baad confirm karunga.\n\n${bookingSummary(merged)}`);
  if (config.requireApproval) await notifyApprovers(request);
  else await executeApproved();
}

async function start() {
  const { state: authState, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion().catch(() => ({ version: undefined }));
  // This VM reaches the internet through an HTTP proxy; the WhatsApp
  // WebSocket must CONNECT through it or TLS fails.
  const proxyUrl = process.env.HTTPS_PROXY || process.env.https_proxy;
  const agent = proxyUrl ? new HttpsProxyAgent(proxyUrl) : undefined;
  sock = makeWASocket({ auth: authState, version, printQRInTerminal: false, agent, fetchAgent: agent });
  sock.ev.on("creds.update", async () => {
    await saveCreds();
    backupState().catch((e) => log("cloud backup failed", e?.message ?? e));
  });
  const botNumber = normalizePhone(process.env.BOT_NUMBER || config.botNumber);
  let pairingRequested = false;
  async function requestPairing() {
    if (!botNumber || authState.creds.registered || pairingRequested) return;
    pairingRequested = true;
    try {
      const code = await sock.requestPairingCode(botNumber);
      runtime.pairingCode = code;
      writeFileSync(join(STATE_DIR, "pairing-code.txt"), code);
      log(`PAIRING_CODE ${code} for +${botNumber}`);
    } catch (err) {
      pairingRequested = false;
      log("Pairing code request failed, QR use karo", err?.message ?? err);
    }
  }
  sock.ev.on("connection.update", (update) => {
    const { connection, lastDisconnect, qr } = update;
    if (connection) runtime.connection = connection;
    if (qr) {
      runtime.qr = qr;
      log("QR scan karo dedicated bot number se: WhatsApp > Linked devices > Link a device");
      qrcode.generate(qr, { small: true });
      QRCode.toFile(join(STATE_DIR, "qr.png"), qr, { width: 640 }).catch((e) => log("QR PNG failed", e));
      requestPairing();
    }
    if (connection === "open") {
      log(`Connected. Staff allowlist: ${config.staff.map((s) => s.name).join(", ") || "none"}`);
      log(`Approvers: ${config.approvers.map((s) => s.name).join(", ") || "NOT CONFIGURED"}`);
      log(`AsiaTech execution mode: ${executionMode()}`);
    }
    if (connection === "close") {
      const code = lastDisconnect?.error?.output?.statusCode;
      if (code === DisconnectReason.loggedOut) {
        log("Logged out. Auth state clear karke dobara QR scan karna hoga.");
        process.exit(1);
      }
      log("Connection closed, reconnecting…", code ?? "");
      setTimeout(() => start().catch((e) => log("Reconnect failed", e)), 3000);
    }
  });
  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify") return;
    for (const msg of messages) {
      try {
        await handleMessage(msg);
      } catch (err) {
        log("handleMessage error", err);
      }
    }
  });
}

runtime.botNumber = normalizePhone(process.env.BOT_NUMBER || config.botNumber);
startHttpServer();
setInterval(() => executeApproved().catch((e) => log("executeApproved error", e)), 5000);
setInterval(() => backupState().catch((e) => log("cloud backup failed", e?.message ?? e)), 60_000);
restoreState()
  .then((n) => {
    if (cloudSyncEnabled) log(`Cloud state restored: ${n} files`);
    // Config may have been restored from cloud; reload it.
    Object.assign(config, loadConfig());
    runtime.botNumber = normalizePhone(process.env.BOT_NUMBER || config.botNumber);
    state = loadState();
    return start();
  })
  .catch((err) => {
  log("Fatal", err);
  process.exit(1);
});
