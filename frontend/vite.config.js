import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const nodeModules = fileURLToPath(new URL("./node_modules/", import.meta.url));

function readPkgJson(dir) {
  const pkgPath = path.join(dir, "package.json");
  if (!fs.existsSync(pkgPath)) return null;
  try {
    return JSON.parse(fs.readFileSync(pkgPath, "utf8"));
  } catch {
    return null;
  }
}

function resolveDepDir(dep, fromDir) {
  let cur = fromDir;
  while (cur && cur.length >= nodeModules.length - 1) {
    const nested = path.join(cur, "node_modules", dep);
    if (fs.existsSync(path.join(nested, "package.json"))) return nested;
    const parent = path.dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  const top = path.join(nodeModules, dep);
  return fs.existsSync(path.join(top, "package.json")) ? top : null;
}

function collectVendorDeps(roots, exclude = new Set()) {
  const collected = new Set();
  const visitedDirs = new Set();
  const queue = [];

  for (const root of roots) {
    if (!root || exclude.has(root) || root.startsWith("@types/")) continue;
    collected.add(root);
    const dir = path.join(nodeModules, root);
    if (fs.existsSync(path.join(dir, "package.json"))) {
      queue.push(dir);
    }
  }

  while (queue.length > 0) {
    const pkgDir = queue.shift();
    if (visitedDirs.has(pkgDir)) continue;
    visitedDirs.add(pkgDir);
    const pkg = readPkgJson(pkgDir);
    const deps = pkg?.dependencies;
    if (!deps || typeof deps !== "object") continue;
    for (const dep of Object.keys(deps)) {
      if (!dep || exclude.has(dep) || dep.startsWith("@types/")) continue;
      collected.add(dep);
      const depDir = resolveDepDir(dep, pkgDir);
      if (depDir && !visitedDirs.has(depDir)) {
        queue.push(depDir);
      }
    }
  }

  return collected;
}

function escapePkgPattern(pkg) {
  return pkg
    .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    .replace(/\//g, "[\\\\/]");
}

function vendorTest(roots, exclude = new Set()) {
  const pkgs = [...collectVendorDeps(roots, exclude)].sort();
  const inner = pkgs.map(escapePkgPattern).join("|");
  return new RegExp(`[\\\\/]node_modules[\\\\/](?:${inner})[\\\\/]`);
}

const REACT_ROOTS = ["react", "react-dom", "react-router", "scheduler"];
const reactPkgs = collectVendorDeps(REACT_ROOTS);

// The open-source on-device OCR (src/lib/os/ocr, copied verbatim from OpenTakeoff) sits one folder deeper here than in
// the open-source tree (lib/os/ocr, not lib/ocr), so its one relative import into node_modules
// ("../../../node_modules/ppu-paddle-ocr/…") lands in src/; send it to this package's node_modules. And ppu-paddle-ocr
// imports the bare `onnxruntime-web`, which would bundle ORT's default (jsep) build; point ppu alone at the webgpu entry,
// as the open-source build does, so the OCR worker uses the one asyncify runtime its wasm check expects. Scoped to ppu's
// own imports so the SAM click model (lib/samclick.js, the jsep build) keeps its runtime.
function osOcrResolve() {
  return {
    name: "os-ocr-resolve",
    enforce: "pre",
    async resolveId(source, importer) {
      const m = source.startsWith(".") ? /\/node_modules\/(ppu-paddle-ocr\/.*)$/.exec(source) : null;
      if (m) return nodeModules + m[1];
      if (source === "onnxruntime-web" && importer && /[\\/]ppu-(paddle-ocr|ocv)[\\/]/.test(importer)) {
        return this.resolve("onnxruntime-web/webgpu", importer, { skipSelf: true });
      }
      return null;
    },
    transform(code, id) {
      if (!/[\\/]onnxruntime-web[\\/]/.test(id) || !code.includes(".wasm")) return null;
      const rewritten = code.replace(
        /new\s+URL\(\s*["'](ort-wasm[^"']*\.wasm)["']\s*,\s*import\.meta\.url\s*\)/g,
        'new URL("/api/os-models/ort/$1", globalThis.location?.origin || "http://localhost")'
      );
      if (rewritten === code) return null;
      return { code: rewritten, map: null };
    },
  };
}

// Build straight into the backend's static dir so FastAPI serves the SPA.
// Dev server proxies /api to uvicorn on :8000 by default; override VITE_PORT /
// VITE_API_TARGET to run a second checkout (e.g. a git worktree) on its own ports
// without colliding with the primary tree.
export default defineConfig({
  plugins: [osOcrResolve(), react()],
  // the OCR and door-detector workers (src/lib/ocr.worker.ts, src/lib/doorDetect.worker.ts) lazy-import their runtime,
  // which needs code-splitting inside the worker bundle: only the ES format supports that
  worker: { format: "es", plugins: () => [osOcrResolve()] },
  server: {
    port: Number(process.env.VITE_PORT) || 5173,
    proxy: {
      "/api": process.env.VITE_API_TARGET || "http://localhost:8000",
    },
  },
  build: {
    outDir: "../backend/static",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        // Vite 8 / Rolldown codeSplitting with includeDependenciesRecursively: false keeps
        // lazy vendor chunks (pdfjs-dist, three, react-data-grid, jsts/turf) from pulling in
        // shared React or Vite preload helpers onto the initial boot modulepreload graph,
        // while transitive package closure keeps vendor chunks from importing back into app
        // chunks and causing circular-evaluation TypeError crashes.
        codeSplitting: {
          includeDependenciesRecursively: false,
          groups: [
            { name: "vendor-react", priority: 40, test: vendorTest(REACT_ROOTS) },
            { name: "vendor-i18n", priority: 30, test: vendorTest(["i18next", "react-i18next"], reactPkgs) },
            { name: "vendor-pdf", priority: 20, test: vendorTest(["pdfjs-dist"], reactPkgs) },
            { name: "vendor-three", priority: 20, test: vendorTest(["three"], reactPkgs) },
            { name: "vendor-grid", priority: 20, test: vendorTest(["react-data-grid"], reactPkgs) },
            {
              name: "vendor-geo",
              priority: 20,
              test: vendorTest(
                [
                  "jsts",
                  "@turf",
                  "@turf/boolean-contains",
                  "@turf/boolean-overlap",
                  "@turf/difference",
                  "@turf/helpers",
                  "flatbush",
                  "kdbush",
                  "robust-predicates",
                ],
                reactPkgs
              ),
            },
          ],
        },
      },
    },
  },
});
