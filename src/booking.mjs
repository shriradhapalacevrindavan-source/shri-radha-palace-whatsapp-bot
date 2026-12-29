import { spawn } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { formatBooking } from "./core.mjs";

const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
import { existsSync } from "node:fs";
const CLIENT = process.env.ASIATECH_CLIENT
  ? resolve(process.env.ASIATECH_CLIENT)
  : existsSync(resolve(projectRoot, "asiatech_client.py"))
    ? resolve(projectRoot, "asiatech_client.py")
    : resolve(projectRoot, "../asiatech_client.py");

// Live booking creation is OFF unless BOOKING_EXECUTION=live AND the
// AsiaTech credentials are present in the environment. Otherwise the
// client runs in its default dry-run mode and nothing is created.
export function executionMode() {
  const live = process.env.BOOKING_EXECUTION === "live";
  const hasCreds = Boolean(process.env.ASIATECH_USERNAME && process.env.ASIATECH_PASSWORD);
  return live && hasCreds ? "live" : "dry-run";
}

export function runCreateBooking(fields) {
  const mode = executionMode();
  const args = [CLIENT, "create-booking", "--format-stdin"];
  if (mode === "live") args.push("--confirm");
  return new Promise((resolvePromise) => {
    const child = spawn("python3", args, { env: process.env });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => child.kill("SIGKILL"), 120_000);
    child.stdout.on("data", (d) => (stdout += d));
    child.stderr.on("data", (d) => (stderr += d));
    child.on("error", (err) => {
      clearTimeout(timer);
      resolvePromise({ mode, ok: false, output: String(err) });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolvePromise({ mode, ok: code === 0, output: (stdout || stderr).trim().slice(0, 3000) });
    });
    child.stdin.end(`${formatBooking(fields)}\n`);
  });
}
