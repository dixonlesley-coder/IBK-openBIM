// Guard against circular static ES module imports between Vite/Rolldown chunks.
//
// In v1.7.0-v1.7.3, narrow vendor-geo / vendor-i18n regexes combined with
// includeDependenciesRecursively: false leaked transitive CJS deps (such as
// fastpriorityqueue for jsts) into TakeoffCanvas-*.js, producing a static cycle
// (TakeoffCanvas -> vendor-geo -> TakeoffCanvas) that crashed the canvas route
// on load with `TypeError: t is not a function`.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const STATIC_DIR = path.join(ROOT, "backend", "static");
const ASSETS_DIR = path.join(STATIC_DIR, "assets");
const INDEX_HTML = path.join(STATIC_DIR, "index.html");
const VITE_CFG = path.join(ROOT, "frontend", "vite.config.js");

const cfgText = fs.readFileSync(VITE_CFG, "utf8");
assert.ok(cfgText.includes("codeSplitting"), "frontend/vite.config.js must configure codeSplitting");

if (!fs.existsSync(INDEX_HTML) || !fs.existsSync(ASSETS_DIR)) {
  if (process.env.REQUIRE_STATIC === "1") {
    assert.fail(`Built frontend assets missing at ${STATIC_DIR}; run (cd frontend && npm run build) first`);
  }
  console.log("test_vite_chunk_graph: skipped static bundle checks (backend/static not built yet)");
  process.exit(0);
}

// 1. No .wasm files shipped in backend/static (served via /api/os-models/ort/).
function findWasm(dir, out = []) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, ent.name);
    if (ent.isDirectory()) findWasm(p, out);
    else if (ent.name.endsWith(".wasm")) out.push(path.relative(STATIC_DIR, p));
  }
  return out;
}
const wasmFiles = findWasm(STATIC_DIR);
assert.deepEqual(wasmFiles, [], `Unexpected .wasm files in backend/static: ${wasmFiles.join(", ")}`);

// 2. index.html must not eagerly modulepreload lazy vendor chunks.
const indexHtml = fs.readFileSync(INDEX_HTML, "utf8");
const preloads = [...indexHtml.matchAll(/<link[^>]+rel="modulepreload"[^>]+href="([^"]+)"/g)].map((m) => m[1]);
for (const lazyVendor of ["vendor-pdf", "vendor-three", "vendor-grid", "vendor-geo"]) {
  const bad = preloads.filter((href) => href.includes(lazyVendor));
  assert.deepEqual(bad, [], `index.html must not eagerly modulepreload ${lazyVendor}: ${bad.join(", ")}`);
}

// 3. Static import graph across all built JS chunks must have zero cycles and
//    no vendor-* chunk may statically import an app chunk.
const jsFiles = fs.readdirSync(ASSETS_DIR).filter((f) => f.endsWith(".js"));
assert.ok(jsFiles.length > 0, "Expected built JS chunks in backend/static/assets");

const staticImportRe = /(?:import|export)[^;]*?from\s*["']\.\/([^"']+\.js)["']/g;
const graph = new Map();
for (const file of jsFiles) {
  const code = fs.readFileSync(path.join(ASSETS_DIR, file), "utf8");
  const deps = new Set();
  for (const m of code.matchAll(staticImportRe)) {
    deps.add(m[1]);
  }
  graph.set(file, [...deps]);
}

const allowedVendorDep = (dep) =>
  dep.startsWith("vendor-") || dep.startsWith("rolldown-runtime-") || dep.startsWith("preload-helper-");

const badVendorImports = [];
for (const [file, deps] of graph.entries()) {
  if (!file.startsWith("vendor-")) continue;
  for (const dep of deps) {
    if (!allowedVendorDep(dep)) {
      badVendorImports.push(`${file} -> ${dep}`);
    }
  }
}
assert.deepEqual(
  badVendorImports,
  [],
  `Vendor chunks must not statically import app chunks:\n  ${badVendorImports.join("\n  ")}`
);

const cycles = [];
const state = new Map(); // 0/undef = unvisited, 1 = visiting, 2 = done
function dfs(node, stack) {
  state.set(node, 1);
  for (const dep of graph.get(node) || []) {
    const st = state.get(dep) || 0;
    if (st === 1) {
      const idx = stack.indexOf(dep);
      cycles.push(stack.slice(idx).concat(dep).join(" -> "));
    } else if (st === 0 && graph.has(dep)) {
      dfs(dep, stack.concat(dep));
    }
  }
  state.set(node, 2);
}
for (const file of graph.keys()) {
  if (!state.get(file)) dfs(file, [file]);
}
assert.deepEqual(cycles, [], `Static ES module import cycles found:\n  ${cycles.join("\n  ")}`);

console.log(`test_vite_chunk_graph: ok (${jsFiles.length} chunks, 0 cycles, 0 vendor->app imports, 0 wasm)`);
