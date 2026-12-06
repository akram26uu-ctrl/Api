// Writes .br and .gz next to each text asset in dist/assets so server.mjs can
// serve compressed files without compressing on every request.
import { readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { brotliCompressSync, constants, gzipSync } from "node:zlib";

const assets = path.join(path.dirname(fileURLToPath(import.meta.url)), "dist", "assets");
const TEXT = new Set([".js", ".css", ".json", ".svg"]);
let saved = 0;
for (const name of readdirSync(assets)) {
  const file = path.join(assets, name);
  if (!TEXT.has(path.extname(name)) || statSync(file).size < 1024) continue;
  const body = readFileSync(file);
  const br = brotliCompressSync(body, { params: { [constants.BROTLI_PARAM_QUALITY]: 11, [constants.BROTLI_PARAM_SIZE_HINT]: body.length } });
  writeFileSync(file + ".br", br);
  writeFileSync(file + ".gz", gzipSync(body, { level: 9 }));
  saved += body.length - br.length;
}
// The HTML shell carries the pre-rendered home page, so compress it too.
const indexFile = path.join(assets, "..", "index.html");
const indexBody = readFileSync(indexFile);
writeFileSync(indexFile + ".br", brotliCompressSync(indexBody, { params: { [constants.BROTLI_PARAM_QUALITY]: 11 } }));
writeFileSync(indexFile + ".gz", gzipSync(indexBody, { level: 9 }));
console.log(`precompress: brotli saves ${(saved / 1024).toFixed(0)} KiB across dist/assets`);
