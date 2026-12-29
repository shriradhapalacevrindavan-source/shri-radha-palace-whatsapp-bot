// Tiny HTTP server for Cloudflare Container health checks and a private
// QR / pairing-code page (ADMIN_TOKEN required) so Shri can link the bot
// number from the browser without QR expiry races in chat.
import { createServer } from "node:http";
import QRCode from "qrcode";

export const runtime = {
  connection: "starting",
  qr: "",
  pairingCode: "",
  botNumber: "",
  startedAt: new Date().toISOString(),
};

function authorized(req, url) {
  const token = process.env.ADMIN_TOKEN || "";
  if (!token) return false;
  return req.headers["x-admin-token"] === token || url.searchParams.get("token") === token;
}

export function startHttpServer() {
  const port = Number(process.env.PORT || 8080);
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://localhost");
    if (url.pathname === "/health") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: true, connection: runtime.connection }));
      return;
    }
    if (!authorized(req, url)) {
      res.writeHead(401, { "content-type": "text/plain" });
      res.end("Unauthorized");
      return;
    }
    if (url.pathname === "/qr.png" && runtime.qr) {
      const png = await QRCode.toBuffer(runtime.qr, { width: 640 });
      res.writeHead(200, { "content-type": "image/png", "cache-control": "no-store" });
      res.end(png);
      return;
    }
    if (url.pathname === "/" || url.pathname === "/status") {
      const token = encodeURIComponent(url.searchParams.get("token") || "");
      res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
      res.end(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shri Radha Palace WhatsApp Bot</title>
<body style="font-family:system-ui;max-width:520px;margin:24px auto;padding:0 16px;text-align:center">
<h2>Shri Radha Palace WhatsApp Bot</h2>
<p>Bot number: <b>+${runtime.botNumber || "?"}</b><br>Status: <b>${runtime.connection}</b></p>
${runtime.connection === "open" ? "<p>✅ Linked and online.</p>" : `
<p>Bot phone par <b>WhatsApp → Settings → Linked devices → Link a device</b> kholo.</p>
${runtime.pairingCode ? `<p>Pairing code:<br><b style="font-size:32px;letter-spacing:2px">${runtime.pairingCode}</b><br><small>Link with phone number instead mein ye code daalo.</small></p>` : ""}
${runtime.qr ? `<p>Ya QR scan karo (page har 20s mein refresh hota hai):</p><img src="/qr.png?token=${token}" width="320" height="320">` : "<p>QR generate ho raha hai…</p>"}
<script>setTimeout(()=>location.reload(),20000)</script>`}
</body>`);
      return;
    }
    res.writeHead(404);
    res.end("Not found");
  });
  server.listen(port, () => console.log(`HTTP server on :${port} (/health, /?token=ADMIN_TOKEN)`));
  return server;
}
