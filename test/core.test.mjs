import assert from "node:assert/strict";
import test from "node:test";
import {
  findPerson,
  formatBooking,
  isDmJid,
  isGroupJid,
  missingFields,
  normalizePhone,
  parseBooking,
  senderPhone,
} from "../src/core.mjs";

const FULL = `Guest Name: Test Guest
Guest Email: test@example.com
Guest Number: 9876543210
Created By: Lokesh
Check-in: 15-01-2027
Check-out: 18-01-2027
Room Type: Deluxe Room
Number of Rooms: 3
Adults Per Room: 2
Price Per Room/Per Night: 2000
Received Amount: 500`;

test("parses the full set format with no missing fields", () => {
  const { fields, matched } = parseBooking(FULL);
  assert.equal(matched, 11);
  assert.deepEqual(missingFields(fields), []);
  assert.equal(formatBooking(fields), FULL);
});

test("reports only the missing fields, assumes nothing", () => {
  const { fields } = parseBooking("Guest Name: A\nCheck-in: 15-01-2027");
  const missing = missingFields(fields);
  assert.ok(missing.includes("Price Per Room/Per Night"));
  assert.ok(!missing.includes("Guest Name"));
  assert.equal(missing.length, 9);
});

test("allowlist matching normalizes Indian numbers", () => {
  assert.equal(normalizePhone("6392431465"), "916392431465");
  assert.equal(normalizePhone("+91 63924 31465"), "916392431465");
  const staff = [{ name: "Lokesh", number: "916392431465" }];
  assert.equal(findPerson(staff, "6392431465")?.name, "Lokesh");
  assert.equal(findPerson(staff, "9999999999"), null);
});

test("DM only: groups are not DMs", () => {
  assert.equal(isDmJid("916392431465@s.whatsapp.net"), true);
  assert.equal(isDmJid("123456789@lid"), true);
  assert.equal(isGroupJid("120363000000000000@g.us"), true);
  assert.equal(isDmJid("120363000000000000@g.us"), false);
});

test("sender phone resolves through @lid alt JID", () => {
  assert.equal(
    senderPhone({ remoteJid: "123456789@lid", remoteJidAlt: "916392431465@s.whatsapp.net" }),
    "916392431465",
  );
  assert.equal(senderPhone({ remoteJid: "916392431465@s.whatsapp.net" }), "916392431465");
  assert.equal(senderPhone({ remoteJid: "123456789@lid" }), "");
});
