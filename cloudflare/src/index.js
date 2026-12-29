import { Container } from "@cloudflare/containers";

// One container instance runs the Baileys WhatsApp DM bot 24/7.
// This Durable Object also stores the bot's auth/session files, because
// container disk is ephemeral: the bot restores them on boot and backs
// them up every minute via /internal/* (ADMIN_TOKEN required).
export class BotContainer extends Container {
  defaultPort = 8080;
  sleepAfter = "30m"; // cron ping every 5 minutes keeps it awake
  pingEndpoint = "container/health";

  constructor(ctx, env) {
    super(ctx, env);
    this.envVars = {
      PORT: "8080",
      BOT_STATE_DIR: "/data",
      BOT_NUMBER: env.BOT_NUMBER || "",
      ADMIN_TOKEN: env.ADMIN_TOKEN || "",
      WORKER_URL: env.WORKER_URL || "",
      BOOKING_EXECUTION: env.BOOKING_EXECUTION || "dry-run",
      ASIATECH_USERNAME: env.ASIATECH_USERNAME || "",
      ASIATECH_PASSWORD: env.ASIATECH_PASSWORD || "",
    };
  }

  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/internal/")) {
      if (!this.env.ADMIN_TOKEN || request.headers.get("x-admin-token") !== this.env.ADMIN_TOKEN) {
        return new Response("Unauthorized", { status: 401 });
      }
      if (url.pathname === "/internal/list") {
        const entries = await this.ctx.storage.list({ prefix: "file:" });
        return Response.json({ files: [...entries.keys()].map((k) => k.slice(5)) });
      }
      if (url.pathname === "/internal/file") {
        const path = url.searchParams.get("path") || "";
        if (!path || path.includes("..")) return new Response("Bad path", { status: 400 });
        if (request.method === "PUT") {
          await this.ctx.storage.put(`file:${path}`, await request.arrayBuffer());
          return Response.json({ ok: true });
        }
        const data = await this.ctx.storage.get(`file:${path}`);
        if (!data) return new Response("Not found", { status: 404 });
        return new Response(data);
      }
      return new Response("Not found", { status: 404 });
    }
    return super.fetch(request);
  }
}

function bot(env) {
  return env.BOT_CONTAINER.getByName("bot");
}

export default {
  async fetch(request, env) {
    return bot(env).fetch(request);
  },
  // Keep the container (and WhatsApp connection) awake.
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(bot(env).fetch(new Request("http://container/health")).catch(() => {}));
  },
};
