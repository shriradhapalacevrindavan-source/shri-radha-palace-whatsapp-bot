// CLI approval fallback (when no WhatsApp approver is configured):
//   node src/approve.mjs list
//   node src/approve.mjs approve BKXXXX
//   node src/approve.mjs reject BKXXXX
// The running bot polls state every 5s and executes approved requests.
import { loadState, saveState } from "./state.mjs";

const [command, id] = process.argv.slice(2);
const state = loadState();

if (!command || command === "list") {
  const pending = state.requests.filter((r) => r.status === "pending");
  console.log(pending.length ? pending.map((r) => `${r.id}  ${r.staffName}  ${r.fields["Guest Name"]}  ${r.fields["Check-in"]}`).join("\n") : "No pending requests.");
  process.exit(0);
}

const request = state.requests.find((r) => r.id === String(id ?? "").toUpperCase());
if (!request || request.status !== "pending") {
  console.error(`Pending request not found: ${id}`);
  process.exit(1);
}
request.status = command === "approve" ? "approved" : "rejected";
request.decidedBy = "CLI";
request.decidedAt = new Date().toISOString();
saveState(state);
console.log(`${request.id} -> ${request.status}`);
