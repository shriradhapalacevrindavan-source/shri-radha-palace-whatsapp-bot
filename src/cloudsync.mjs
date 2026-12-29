// Persist bot state (WhatsApp auth session, config, pending requests) to
// Cloudflare Durable Object storage via the Worker, because a Cloudflare
// Container's local disk is ephemeral. No-op when WORKER_URL/ADMIN_TOKEN
// are not set (local runs).
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { STATE_DIR } from "./state.mjs";

const WORKER_URL = (process.env.WORKER_URL || "").replace(/\/$/, "");
const ADMIN_TOKEN = process.env.ADMIN_TOKEN || "";
const SYNC_FILES = [/^auth\//, /^config\.json$/, /^state\.json$/];

export const cloudSyncEnabled = Boolean(WORKER_URL && ADMIN_TOKEN);

async function call(path, options = {}) {
  const res = await fetch(`${WORKER_URL}${path}`, {
    ...options,
    headers: { "x-admin-token": ADMIN_TOKEN, ...(options.headers ?? {}) },
  });
  if (!res.ok) throw new Error(`cloudsync ${path} -> ${res.status}`);
  return res;
}

function walk(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = join(dir, entry.name);
    return entry.isDirectory() ? walk(full) : [full];
  });
}

export async function restoreState() {
  if (!cloudSyncEnabled) return 0;
  const res = await call("/internal/list");
  const { files } = await res.json();
  let restored = 0;
  for (const file of files ?? []) {
    if (!SYNC_FILES.some((re) => re.test(file))) continue;
    const data = await (await call(`/internal/file?path=${encodeURIComponent(file)}`)).arrayBuffer();
    const target = join(STATE_DIR, file);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, Buffer.from(data));
    restored += 1;
  }
  return restored;
}

let backingUp = false;
export async function backupState() {
  if (!cloudSyncEnabled || backingUp) return 0;
  backingUp = true;
  try {
    let sent = 0;
    for (const full of walk(STATE_DIR)) {
      const rel = relative(STATE_DIR, full);
      if (!SYNC_FILES.some((re) => re.test(rel))) continue;
      if (statSync(full).size > 5_000_000) continue;
      await call(`/internal/file?path=${encodeURIComponent(rel)}`, {
        method: "PUT",
        body: readFileSync(full),
      });
      sent += 1;
    }
    return sent;
  } finally {
    backingUp = false;
  }
}
