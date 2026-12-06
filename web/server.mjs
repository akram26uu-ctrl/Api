import express from "express";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseDirectAccountRequest, parseProxyRequest } from "./proxy-utils.mjs";

const app = express();
const here = path.dirname(fileURLToPath(import.meta.url));
const dist = path.join(here, "dist");
const port = Number.parseInt(process.env.PORT || "8080", 10);
const maxBodyBytes = Number.parseInt(process.env.MAX_PROXY_BODY_BYTES || "1048576", 10);

app.disable("x-powered-by");

// Set once the shell is read (below): it lists the hashes of the page's own inline scripts.
let contentSecurityPolicy = null;

// Baseline browser security headers for every response (pages, assets and proxied API calls).
// HSTS is production-only so local HTTP development keeps working.
app.use((_req, res, next) => {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("X-Frame-Options", "DENY");
  res.setHeader("Referrer-Policy", "strict-origin-when-cross-origin");
  res.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (process.env.NODE_ENV === "production") {
    res.setHeader("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
  }
  if (contentSecurityPolicy) res.setHeader("Content-Security-Policy", contentSecurityPolicy);
  next();
});
app.use(express.raw({ type: () => true, limit: maxBodyBytes }));

function getControlPlaneBase() {
  const raw = (process.env.ORDIUM_CONTROL_PLANE_URL || "http://control-plane:8010").trim();
  const base = new URL(raw);
  const approvedInternalHttp = base.protocol === "http:"
    && base.hostname === "control-plane" && base.port === "8010";
  if (process.env.NODE_ENV === "production" && base.protocol !== "https:" && !approvedInternalHttp) {
    throw new Error("Control Plane must use HTTPS unless it is the private Compose service");
  }
  if (!["http:", "https:"].includes(base.protocol) || base.username || base.password) {
    throw new Error("Control Plane URL is invalid");
  }
  return base;
}

function copyRequestHeaders(req, names, bodyPresent) {
  const headers = new Headers();
  for (const name of names) {
    const value = req.headers[name];
    if (typeof value === "string") headers.set(name, value);
  }
  if (bodyPresent && !headers.has("content-type")) headers.set("content-type", "application/json");
  return headers;
}

function setProxyResponseHeaders(upstream, res, mode) {
  const names = mode === "dashboard"
    ? ["content-type", "cache-control", "x-request-id", "retry-after", "www-authenticate",
       "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
       "x-ordium-export-truncated", "x-ordium-export-rows"]
    : ["content-type", "cache-control", "x-request-id", "www-authenticate"];

  for (const name of names) {
    const value = upstream.headers.get(name);
    if (value) res.setHeader(name, value);
  }

  if (mode === "account") {
    const cookies = typeof upstream.headers.getSetCookie === "function"
      ? upstream.headers.getSetCookie()
      : (upstream.headers.get("set-cookie") ? [upstream.headers.get("set-cookie")] : []);
    if (cookies.length) res.setHeader("set-cookie", cookies);
  }
}

async function proxyRequest(req, res, mode, directAccountRoute = false) {
  const allowedMethods = mode === "dashboard"
    ? new Set(["GET", "POST", "PUT", "PATCH", "DELETE"])
    : new Set(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]);

  if (!allowedMethods.has(req.method)) {
    res.setHeader("Allow", [...allowedMethods].join(", "));
    res.status(405).json({ detail: "Method not allowed" });
    return;
  }

  let parsed;
  try {
    parsed = directAccountRoute
      ? parseDirectAccountRequest(req.originalUrl)
      : parseProxyRequest(mode, req.originalUrl);
  } catch {
    res.status(404).json({ detail: mode === "dashboard" ? "Dashboard endpoint not found" : "Not found" });
    return;
  }

  let base;
  try {
    base = getControlPlaneBase();
  } catch {
    res.status(503).json({ detail: "ORDIUM account service proxy is not configured." });
    return;
  }

  const target = new URL(parsed.path, base);
  target.search = parsed.search;
  const accountHeaders = ["accept", "content-type", "cookie", "origin", "x-request-id"];
  const dashboardHeaders = [
    "accept", "content-type", "cookie", "origin", "x-request-id",
    "x-ordium-environment", "x-ordium-store-id", "x-ordium-client-version", "x-ordium-workspace",
    "idempotency-key", "x-device-fingerprint", "x-simulation-ip",
  ];
  const hasBody = !["GET", "HEAD"].includes(req.method) && Buffer.isBuffer(req.body) && req.body.length > 0;
  const headers = copyRequestHeaders(req, mode === "account" ? accountHeaders : dashboardHeaders, hasBody);
  // nginx sets X-Real-IP to the browser address. Forward it so the Control Plane rate-limits per
  // visitor instead of treating every user as this proxy. Client-sent copies are never forwarded:
  // copyRequestHeaders only copies the allow-listed names above.
  const realIp = typeof req.headers["x-real-ip"] === "string" ? req.headers["x-real-ip"].trim() : "";
  if (realIp && /^[0-9a-fA-F:.]{2,45}$/.test(realIp)) headers.set("x-ordium-client-ip", realIp);

  try {
    const upstream = await fetch(target, {
      method: req.method,
      headers,
      body: hasBody ? req.body : undefined,
      redirect: "manual",
      signal: AbortSignal.timeout(20_000),
    });

    res.status(upstream.status);
    setProxyResponseHeaders(upstream, res, mode);
    if (req.method === "HEAD" || [204, 304].includes(upstream.status)) {
      res.end();
      return;
    }
    res.end(Buffer.from(await upstream.arrayBuffer()));
  } catch {
    res.status(502).json({
      detail: mode === "dashboard"
        ? "Unable to reach the ORDIUM dashboard service."
        : "Unable to reach the ORDIUM account service.",
    });
  }
}

app.get("/healthz", (_req, res) => res.status(200).json({ status: "ok" }));

app.get("/readyz", async (_req, res) => {
  const services = [
    ["control-plane", "http://control-plane:8010/healthz"],
    ["api", "http://api:8000/readyz"],
  ];
  const checks = await Promise.all(services.map(async ([name, url]) => {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(2500) });
      return { name, ok: response.ok };
    } catch {
      return { name, ok: false };
    }
  }));
  const ready = checks.every((item) => item.ok);
  res.status(ready ? 200 : 503).json({ status: ready ? "ready" : "not_ready", checks });
});

app.all("/api/account", (req, res) => proxyRequest(req, res, "account"));
app.all("/api/account/*", (req, res) => proxyRequest(req, res, "account", true));
app.all("/api/dashboard", (req, res) => proxyRequest(req, res, "dashboard"));
app.use("/api", (_req, res) => res.status(404).json({ detail: "Not found" }));
// Vite names files under /assets by content hash, so they never change: cache for a year.
const IMMUTABLE = "public, max-age=31536000, immutable";
const assetsDir = path.join(dist, "assets");
const COMPRESSIBLE = {
  ".js": "application/javascript; charset=UTF-8",
  ".css": "text/css; charset=UTF-8",
  ".json": "application/json; charset=UTF-8",
  ".svg": "image/svg+xml",
};
const ENCODINGS = [["br", ".br"], ["gzip", ".gz"]];

// Serve the .br/.gz files written at build time (precompress.mjs) when the browser accepts them.
app.use("/assets", (req, res, next) => {
  if (req.method !== "GET" && req.method !== "HEAD") return next();
  let file;
  try { file = path.resolve(assetsDir, "." + decodeURIComponent(req.path)); } catch { return next(); }
  if (!file.startsWith(assetsDir + path.sep)) return next();
  const type = COMPRESSIBLE[path.extname(file)];
  if (!type) return next();
  res.setHeader("Vary", "Accept-Encoding");
  const accepted = String(req.headers["accept-encoding"] || "");
  for (const [encoding, suffix] of ENCODINGS) {
    if (new RegExp(`(^|[\\s,])${encoding}($|[\\s,;])`).test(accepted) && existsSync(file + suffix)) {
      res.setHeader("Content-Type", type);
      res.setHeader("Content-Encoding", encoding);
      res.setHeader("Cache-Control", IMMUTABLE);
      res.sendFile(file + suffix, (error) => { if (error) next(); });
      return;
    }
  }
  next();
});
app.use(express.static(dist, {
  index: false,
  // dist/.pages holds pre-rendered fragments for shellFor, not pages to serve as-is.
  dotfiles: "ignore",
  setHeaders(res, filePath) {
    res.setHeader("Cache-Control", filePath.startsWith(assetsDir + path.sep) ? IMMUTABLE : "public, max-age=3600");
  },
}));

// index.html carries the pre-rendered home page (prerender.mjs). Other routes get the
// same shell with their own pre-rendered page (dist/.pages) and canonical URL, so
// crawlers and AI assistants read each page's content without running JavaScript.
const CANONICAL = '<link id="canonical" rel="canonical" href="https://www.ordium.dev/" />';
let shellTemplate = null;
try {
  const page = readFileSync(path.join(dist, "index.html"), "utf8");
  const open = '<div id="root">';
  const start = page.indexOf(open);
  const end = page.indexOf('</div><script>if((location.pathname');
  shellTemplate = start >= 0 && end > start
    ? page.slice(0, start) + open + page.slice(end)
    : page;
} catch { /* dist not built: the static handler below still serves index.html */ }

// Pre-rendered #root markup per public page, written by prerender.mjs.
const pagesDir = path.join(dist, ".pages");
const prerendered = new Map();
const guardFor = (route) =>
  `<script>if((location.pathname.replace(/\\/+$/,"")||"/")!==${JSON.stringify(route)})document.getElementById("root").innerHTML=""</script>`;

// Each public page gets its own title and description (search results show these).
const PAGE_META = {
  "/platform": ["المنصة", "كيف تقيّم ORDIUM كل طلب دفع عند الاستلام: الهوية والعنوان والجهاز وسجل التوصيل، مع شرح واضح لكل قرار."],
  "/intelligence": ["ذكاء المخاطر", "اكتشف شبكات الطلبات الوهمية والعملاء الذين يرفضون الطرود بربط الهواتف والعناوين والأجهزة عبر طلباتك."],
  "/security": ["الأمان", "كيف تحمي ORDIUM بيانات متجرك وعملائك: عزل البيانات بين المتاجر والبيئات، والتشفير، وصلاحيات الوصول."],
  "/developers": ["للمطورين", "اربط متجرك بـ ORDIUM عبر واجهة برمجية REST وwebhooks موقّعة لتقييم الطلبات وتأكيدها وشحنها تلقائيًا."],
  "/pricing": ["الأسعار", "خطط ORDIUM لتقييم مخاطر الطلبات وتأكيدها عبر واتساب للمتاجر الإلكترونية بالدفع عند الاستلام."],
  "/docs": ["التوثيق", "توثيق واجهة ORDIUM البرمجية: إنشاء الطلبات، قرارات المخاطر، التأكيد، الشحن والمخزون، والـ webhooks."],
  "/company": ["الشركة", "تعرّف على ORDIUM، منصة تقييم مخاطر طلبات التجارة الإلكترونية قبل الشحن للمتاجر الجزائرية."],
  "/terms": ["شروط الاستخدام", "شروط استخدام منصة ORDIUM."],
  "/privacy": ["سياسة الخصوصية", "كيف تجمع ORDIUM البيانات وتستخدمها وتحميها."],
};
for (const route of Object.keys(PAGE_META)) {
  try { prerendered.set(route, readFileSync(path.join(pagesDir, `${route.slice(1)}.html`), "utf8")); }
  catch { /* Not pre-rendered: the page renders in the browser as before. */ }
}
// Content-Security-Policy: scripts run only from this origin or when their exact text is one of
// the page's own inline scripts (hashed here, so no 'unsafe-inline'). An injected <script> or
// event handler is refused by the browser. Styles stay inline-capable (the UI animates them).
{
  const sha = (text) => `'sha256-${createHash("sha256").update(text, "utf8").digest("base64")}'`;
  const hashes = new Set();
  let handlers = new Set();
  try {
    const page = readFileSync(path.join(dist, "index.html"), "utf8");
    for (const m of page.matchAll(/<script(?![^>]*\bsrc=)(?![^>]*application\/ld\+json)[^>]*>([\s\S]*?)<\/script>/g)) hashes.add(sha(m[1]));
    for (const m of page.matchAll(/\son[a-z]+="([^"]*)"/g)) handlers.add(sha(m[1].replace(/&#39;|&apos;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, "&")));
  } catch { /* dist not built (local dev): no policy */ }
  for (const route of ["/", ...Object.keys(PAGE_META)]) hashes.add(sha(guardFor(route).slice(8, -9)));
  if (hashes.size) {
    const scripts = ["'self'", ...hashes, ...(handlers.size ? ["'unsafe-hashes'", ...handlers] : [])].join(" ");
    contentSecurityPolicy = [
      "default-src 'self'",
      `script-src ${scripts}`,
      "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
      "font-src 'self' data: https://fonts.gstatic.com",
      "img-src 'self' data: blob: https:",
      "connect-src 'self'",
      "worker-src 'self' blob:",
      "object-src 'none'",
      "base-uri 'self'",
      "frame-ancestors 'none'",
      "form-action 'self'",
    ].join("; ");
  }
}

const escapeHtml = (text) => text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function shellFor(requestPath) {
  const clean = /^\/[A-Za-z0-9/_-]*$/.test(requestPath) ? (requestPath.replace(/\/+$/, "") || "/") : "/";
  const url = `https://www.ordium.dev${clean}`;
  let html = shellTemplate
    .replace(CANONICAL, `<link id="canonical" rel="canonical" href="${url}" />`)
    .replace('<meta property="og:url" content="https://www.ordium.dev/" />', `<meta property="og:url" content="${url}" />`);
  const meta = PAGE_META[clean];
  const markup = meta ? prerendered.get(clean) : undefined;
  if (markup) html = html.replace('<div id="root"></div>', () => `<div id="root">${markup}</div>${guardFor(clean)}`);
  if (meta) {
    const title = escapeHtml(`${meta[0]} | ORDIUM (أورديوم)`);
    const description = escapeHtml(meta[1]);
    html = html
      .replace(/<title>[^<]*<\/title>/, `<title>${title}</title>`)
      .replace(/<meta name="description" content="[^"]*" \/>/, `<meta name="description" content="${description}" />`)
      .replace(/<meta property="og:title" content="[^"]*" \/>/, `<meta property="og:title" content="${title}" />`)
      .replace(/<meta property="og:description" content="[^"]*" \/>/, `<meta property="og:description" content="${description}" />`);
  } else if (clean !== "/") {
    // Not a public page (login, register, unknown): keep it out of search results.
    html = html.replace("</head>", '  <meta name="robots" content="noindex" />\n  </head>');
  }
  return html;
}

app.get("*", (req, res, next) => {
  // A missing file (robots.txt, an old chunk, an image) is a real 404, not the app shell.
  // Express routes HEAD here too; uptime monitors and link checkers rely on it.
  if (!["GET", "HEAD"].includes(req.method) || !req.accepts("html") || path.extname(req.path)) {
    res.status(404).end();
    return;
  }
  res.setHeader("Cache-Control", "no-cache");
  if (req.path !== "/" && shellTemplate) {
    res.type("html").send(shellFor(req.path));
    return;
  }
  res.setHeader("Vary", "Accept-Encoding");
  const accepted = String(req.headers["accept-encoding"] || "");
  for (const [encoding, suffix] of ENCODINGS) {
    const compressed = path.join(dist, "index.html" + suffix);
    if (new RegExp(`(^|[\\s,])${encoding}($|[\\s,;])`).test(accepted) && existsSync(compressed)) {
      res.setHeader("Content-Type", "text/html; charset=UTF-8");
      res.setHeader("Content-Encoding", encoding);
      res.sendFile(compressed, (error) => { if (error) next(error); });
      return;
    }
  }
  res.sendFile(path.join(dist, "index.html"), (error) => {
    if (error) next(error);
  });
});

app.use((error, _req, res, _next) => {
  if (error?.type === "entity.too.large") {
    res.status(413).json({ detail: "Request body is too large." });
    return;
  }
  res.status(500).json({ detail: "Internal server error." });
});

app.listen(port, "0.0.0.0", () => {
  console.log("ORDIUM web server listening on port " + port);
});
