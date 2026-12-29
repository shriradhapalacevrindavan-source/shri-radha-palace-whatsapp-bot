// Pure helpers for the Shri Radha Palace 1:1 WhatsApp DM booking bot.
// No WhatsApp / network code here, so this file is fully unit-testable.

export const FIELDS = [
  "Guest Name",
  "Guest Email",
  "Guest Number",
  "Created By",
  "Check-in",
  "Check-out",
  "Room Type",
  "Number of Rooms",
  "Adults Per Room",
  "Price Per Room/Per Night",
  "Received Amount",
];

const FIELD_ALIASES = new Map();
for (const field of FIELDS) FIELD_ALIASES.set(field.toLowerCase(), field);
FIELD_ALIASES.set("check in", "Check-in");
FIELD_ALIASES.set("checkin", "Check-in");
FIELD_ALIASES.set("check out", "Check-out");
FIELD_ALIASES.set("checkout", "Check-out");
FIELD_ALIASES.set("price", "Price Per Room/Per Night");
FIELD_ALIASES.set("price per room per night", "Price Per Room/Per Night");
FIELD_ALIASES.set("received", "Received Amount");
FIELD_ALIASES.set("rooms", "Number of Rooms");
FIELD_ALIASES.set("adults", "Adults Per Room");

export function normalizePhone(value) {
  const digits = String(value ?? "").replace(/\D/g, "");
  if (digits.length === 10) return `91${digits}`; // Indian staff numbers
  return digits;
}

export function phoneFromJid(jid) {
  if (!jid || typeof jid !== "string") return "";
  const user = jid.split("@")[0].split(":")[0];
  return normalizePhone(user);
}

export function isDmJid(jid) {
  return typeof jid === "string" && (jid.endsWith("@s.whatsapp.net") || jid.endsWith("@lid"));
}

export function isGroupJid(jid) {
  return typeof jid === "string" && jid.endsWith("@g.us");
}

// Parse "Label: value" lines in Shri's set booking format.
// Unknown labels are ignored (fixed fields like Source/EP are never asked).
export function parseBooking(text) {
  const fields = {};
  let matched = 0;
  for (const rawLine of String(text ?? "").split(/\r?\n/)) {
    const line = rawLine.trim();
    const idx = line.indexOf(":");
    if (idx <= 0) continue;
    const label = line.slice(0, idx).trim().toLowerCase();
    const value = line.slice(idx + 1).trim();
    const field = FIELD_ALIASES.get(label);
    if (!field) continue;
    matched += 1;
    if (value) fields[field] = value;
  }
  return { fields, matched };
}

export function missingFields(fields) {
  return FIELDS.filter((f) => !String(fields?.[f] ?? "").trim());
}

export function formatBooking(fields) {
  return FIELDS.map((f) => `${f}: ${String(fields?.[f] ?? "").trim()}`).join("\n");
}

export const FORMAT_TEMPLATE = `Booking is format mein bhejo:\n\n${FIELDS.map((f) => `${f}:`).join("\n")}\n\nFixed (bhejne ki zaroorat nahi): Walk-in source, EP meal plan, GST-inclusive price, Bank Transfer, no special requests.`;

export function mask(value) {
  const s = String(value ?? "");
  if (s.includes("@")) {
    const [name, domain] = s.split("@");
    return `${name.slice(0, 2)}***@${domain}`;
  }
  const digits = s.replace(/\D/g, "");
  return digits.length > 4 ? `******${digits.slice(-4)}` : "***";
}

export function bookingSummary(fields, { masked = true } = {}) {
  const email = masked ? mask(fields["Guest Email"]) : fields["Guest Email"];
  const number = masked ? mask(fields["Guest Number"]) : fields["Guest Number"];
  return [
    `Guest: ${fields["Guest Name"]} (${number}, ${email})`,
    `Stay: ${fields["Check-in"]} → ${fields["Check-out"]}`,
    `Room: ${fields["Number of Rooms"]} x ${fields["Room Type"]}, ${fields["Adults Per Room"]} adults/room, EP`,
    `Price Per Room/Per Night: ${fields["Price Per Room/Per Night"]} (GST-inclusive)`,
    `Received Amount: ${fields["Received Amount"]} (Bank Transfer)`,
    `Created By: ${fields["Created By"]}`,
  ].join("\n");
}

export function extractText(message) {
  const m = message?.message;
  if (!m) return "";
  return (
    m.conversation ||
    m.extendedTextMessage?.text ||
    m.imageMessage?.caption ||
    m.videoMessage?.caption ||
    m.documentMessage?.caption ||
    ""
  ).trim();
}

// Sender phone from a Baileys message key, handling @lid addressing
// (where the phone JID arrives in remoteJidAlt / participantAlt).
export function senderPhone(key) {
  for (const jid of [key?.remoteJidAlt, key?.participantAlt, key?.participant, key?.remoteJid]) {
    if (typeof jid === "string" && jid.endsWith("@s.whatsapp.net")) return phoneFromJid(jid);
  }
  return "";
}

export function findPerson(people, phone) {
  const normalized = normalizePhone(phone);
  return (people ?? []).find((p) => normalizePhone(p.number) === normalized) ?? null;
}
