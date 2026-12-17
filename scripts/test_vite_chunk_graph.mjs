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
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const STATIC_DIR = path.join(ROOT, "backend", "static");
const ASSETS_DIR = path.join(STATIC_DIR, "assets");
const INDEX_HTML = path.join(STATIC_DIR, "index.html");
const VITE_CFG = path.join(ROOT, "frontend", "vite.config.js");

const cfgText = fs.readFileSync(VITE_CFG, "utf8");
assert.ok(cfgText.includes("codeSplitting"), "frontend/vite.config.js must configure codeSplitting");

// 0. Verify package-lock.json transitive closure matches vite.config.js vendor regexes.
{
  const viteModPath = path.join(ROOT, "frontend", "node_modules", "vite");
  const lockPath = path.join(ROOT, "frontend", "package-lock.json");
  if (fs.existsSync(viteModPath) && fs.existsSync(lockPath)) {
    const lock = JSON.parse(fs.readFileSync(lockPath, "utf8"));
    const pkgs = lock.packages || {};
    const collectLockDeps = (roots, exclude = new Set()) => {
      const out = new Set();
      const visited = new Set();
      const queue = [...roots];
      while (queue.length > 0) {
        const name = queue.shift();
        if (!name || exclude.has(name) || name.startsWith("@types/")) continue;
        const key = `node_modules/${name}`;
        out.add(name);
        if (visited.has(key) || !pkgs[key]) continue;
        visited.add(key);
        for (const dep of Object.keys(pkgs[key].dependencies || {})) {
          if (!exclude.has(dep) && !dep.startsWith("@types/")) queue.push(dep);
        }
      }
      return out;
    };

    const viteCfgMod = await import(pathToFileURL(VITE_CFG).href);
    const groups = viteCfgMod.default?.build?.rollupOptions?.output?.codeSplitting?.groups || [];
    const byName = Object.fromEntries(groups.map((g) => [g.name, g]));

    const reactSet = collectLockDeps(["react", "react-dom", "react-router", "scheduler"]);
    const expected = {
      "vendor-react": reactSet,
      "vendor-i18n": collectLockDeps(["i18next", "react-i18next"], reactSet),
      "vendor-pdf": collectLockDeps(["pdfjs-dist"], reactSet),
      "vendor-three": collectLockDeps(["three"], reactSet),
      "vendor-grid": collectLockDeps(["react-data-grid"], reactSet),
      "vendor-geo": collectLockDeps(
        [
          "jsts",
          "@turf/boolean-contains",
          "@turf/boolean-overlap",
          "@turf/difference",
          "@turf/helpers",
          "flatbush",
          "kdbush",
          "robust-predicates",
        ],
        reactSet
      ),
    };

    for (const [groupName, deps] of Object.entries(expected)) {
      const group = byName[groupName];
      assert.ok(group && group.test instanceof RegExp, `vite.config.js defines RegExp test for ${groupName}`);
      for (const dep of deps) {
        const posixId = `/workspace/frontend/node_modules/${dep}/index.js`;
        const winId = `C:\\workspace\\frontend\\node_modules\\${dep.replace(/\//g, "\\")}\\index.js`;
        assert.ok(group.test.test(posixId), `${groupName} matches POSIX path for transitive dep ${dep}`);
        assert.ok(group.test.test(winId), `${groupName} matches Windows path for transitive dep ${dep}`);
      }
    }
  }
}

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

// 2. index.html must not eagerly modulepreload lazy vendor or lazy page chunks.
const indexHtml = fs.readFileSync(INDEX_HTML, "utf8");
const preloads = [...indexHtml.matchAll(/<link[^>]+rel="modulepreload"[^>]+href="([^"]+)"/g)].map((m) => m[1]);
for (const lazyChunk of ["vendor-pdf", "vendor-three", "vendor-grid", "vendor-geo", "TakeoffCanvas", "View3D"]) {
  const bad = preloads.filter((href) => href.includes(lazyChunk));
  assert.deepEqual(bad, [], `index.html must not eagerly modulepreload ${lazyChunk}: ${bad.join(", ")}`);
}

// 3. Static import graph across all built JS chunks must have zero cycles and
//    no vendor-* chunk may statically import an app chunk.
const jsFiles = fs.readdirSync(ASSETS_DIR).filter((f) => f.endsWith(".js")).sort();
assert.ok(jsFiles.length > 0, "Expected built JS chunks in backend/static/assets");
const vendorGeoFile = jsFiles.find((f) => /^vendor-geo-.*\.js$/.test(f));
const vendorI18nFile = jsFiles.find((f) => /^vendor-i18n-.*\.js$/.test(f));
const takeoffCanvasFile = jsFiles.find((f) => /^TakeoffCanvas-.*\.js$/.test(f));
assert.ok(vendorGeoFile, "Expected vendor-geo-*.js chunk in backend/static/assets");
assert.ok(vendorI18nFile, "Expected vendor-i18n-*.js chunk in backend/static/assets");
assert.ok(takeoffCanvasFile, "Expected TakeoffCanvas-*.js chunk in backend/static/assets");

function extractStaticImports(code) {
  const deps = new Set();
  const re = /(?:^|[;}\r\n])\s*(?:import|export)\s*(?:[\w*{},\s$]+?\bfrom\s*)?["']\.\/([^"']+\.js)["']/g;
  for (const m of code.matchAll(re)) {
    deps.add(m[1]);
  }
  return [...deps];
}

assert.deepEqual(
  extractStaticImports('import{i as e}from"./a.js";import{D as t}from"./b.js";import"./c.js";export{x}from"./d.js";const y=import("./dyn.js");'),
  ["a.js", "b.js", "c.js", "d.js"],
  "extractStaticImports parses minified static import/export statements and ignores dynamic import()"
);

const graph = new Map();
let totalStaticEdges = 0;
for (const file of jsFiles) {
  const code = fs.readFileSync(path.join(ASSETS_DIR, file), "utf8");
  const deps = extractStaticImports(code);
  graph.set(file, deps);
  totalStaticEdges += deps.length;
}

assert.ok(totalStaticEdges > 50, `Expected > 50 static chunk edges across bundle, got ${totalStaticEdges}`);
assert.ok(
  (graph.get(takeoffCanvasFile) || []).includes(vendorGeoFile),
  `${takeoffCanvasFile} must statically import ${vendorGeoFile}`
);
assert.ok(
  !(graph.get(vendorGeoFile) || []).includes(takeoffCanvasFile),
  `${vendorGeoFile} must not statically import ${takeoffCanvasFile}`
);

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

console.log(`test_vite_chunk_graph: ok (${jsFiles.length} chunks, ${totalStaticEdges} edges, 0 cycles, 0 vendor->app imports, 0 wasm)`);
