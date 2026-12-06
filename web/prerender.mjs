// Renders every public page to static HTML at build time, so crawlers and AI
// assistants that do not run JavaScript can read each page's content.
// - The home page is inlined into #root of dist/index.html.
// - Every other public page is written to dist/.pages/<name>.html as the #root
//   fragment; server.mjs inlines it into the shell for that path. The leading
//   dot keeps express.static from serving these files directly.
// Runs after `vite build` and `vite build --ssr` (see package.json "build").
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const indexPath = path.join(here, "dist", "index.html");
const pagesDir = path.join(here, "dist", ".pages");
const ssrDir = path.join(here, "dist-ssr");

// Same list as public/sitemap.xml and PUBLIC_ROUTES in src/App.tsx.
const ROUTES = ["/", "/platform", "/intelligence", "/security", "/developers", "/pricing", "/docs", "/company", "/terms", "/privacy"];

// The render runs in Node; give it the browser objects the app touches at render time.
const storage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.localStorage ??= storage;
globalThis.sessionStorage ??= storage;

// If the HTML ever reaches a different path (an old cached copy), clear it so the
// browser does not show one page's content under another page's URL.
const guardFor = (route) =>
  `<script>if((location.pathname.replace(/\\/+$/,"")||"/")!==${JSON.stringify(route)})document.getElementById("root").innerHTML=""</script>`;

try {
  const { render } = await import(pathToFileURL(path.join(ssrDir, "entry-prerender.js")).href);
  rmSync(pagesDir, { recursive: true, force: true });
  mkdirSync(pagesDir, { recursive: true });
  const page = readFileSync(indexPath, "utf8");
  if (!page.includes('<div id="root"></div>')) throw new Error("#root placeholder not found in dist/index.html");
  for (const route of ROUTES) {
    const html = await render(route);
    if (!html || html.length < 500) throw new Error(`unexpectedly small render for ${route} (${html?.length ?? 0} chars)`);
    if (html.includes("border-t-[#52D9E8] animate-spin")) throw new Error(`${route} rendered its loading state instead of its content`);
    if (route === "/") {
      writeFileSync(indexPath, page.replace('<div id="root"></div>', () => `<div id="root">${html}</div>${guardFor(route)}`));
    } else {
      writeFileSync(path.join(pagesDir, `${route.slice(1)}.html`), html);
    }
    console.log(`prerender: ${route} (${(html.length / 1024).toFixed(0)} KiB of HTML)`);
  }
} catch (error) {
  // The site still works without it (client rendering), so never fail the build.
  console.warn(`prerender: skipped — ${error.message}`);
  rmSync(pagesDir, { recursive: true, force: true });
} finally {
  rmSync(ssrDir, { recursive: true, force: true });
}
