import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync, appendFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

export const STATE_DIR = process.env.BOT_STATE_DIR
  ? resolve(process.env.BOT_STATE_DIR)
  : resolve(projectRoot, "../../hidden_files/whatsapp-dm-bot-state");

export const AUTH_DIR = join(STATE_DIR, "auth");
const STATE_FILE = join(STATE_DIR, "state.json");
const CONFIG_FILE = process.env.BOT_CONFIG ? resolve(process.env.BOT_CONFIG) : join(STATE_DIR, "config.json");
const AUDIT_FILE = join(STATE_DIR, "audit.jsonl");

export function ensureStateDir() {
  mkdirSync(AUTH_DIR, { recursive: true });
}

export function loadConfig() {
  ensureStateDir();
  if (existsSync(CONFIG_FILE)) {
    const cfg = JSON.parse(readFileSync(CONFIG_FILE, "utf8"));
    return {
      botNumber: cfg.botNumber ?? "",
      staff: cfg.staff ?? [],
      approvers: cfg.approvers ?? [],
      requireApproval: cfg.requireApproval !== false,
    };
  }
  // Safe default: only Lokesh (already named by Shri), no approver yet,
  // so bookings stay pending until Shri configures approval.
  return {
    botNumber: "",
    staff: [{ name: "Lokesh", number: "916392431465" }],
    approvers: [],
    requireApproval: true,
  };
}

const EMPTY = { drafts: {}, requests: [], seenMessageIds: [] };

export function loadState() {
  ensureStateDir();
  if (!existsSync(STATE_FILE)) return structuredClone(EMPTY);
  try {
    return { ...structuredClone(EMPTY), ...JSON.parse(readFileSync(STATE_FILE, "utf8")) };
  } catch {
    return structuredClone(EMPTY);
  }
}

export function saveState(state) {
  ensureStateDir();
  state.seenMessageIds = (state.seenMessageIds ?? []).slice(-1000);
  const tmp = `${STATE_FILE}.tmp`;
  writeFileSync(tmp, JSON.stringify(state, null, 2));
  renameSync(tmp, STATE_FILE);
}

export function audit(event) {
  ensureStateDir();
  appendFileSync(AUDIT_FILE, `${JSON.stringify({ at: new Date().toISOString(), ...event })}\n`);
}
