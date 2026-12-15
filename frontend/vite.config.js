import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const nodeModules = fileURLToPath(new URL("./node_modules/", import.meta.url));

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
        // Vite 8 / Rolldown codeSplitting: keep transitive dependencies inside their
        // own vendor group so lazy vendor chunks (e.g. jsts/@turf -> fastpriorityqueue)
        // never import back from lazy app chunks (TakeoffCanvas <-> vendor-geo cycle
        // caused `TypeError: t is not a function` at runtime). Higher priority on
        // vendor-react / vendor-i18n ensures React stays out of lazy vendor chunks.
        codeSplitting: {
          includeDependenciesRecursively: true,
          groups: [
            { name: "vendor-react", priority: 40, test: /[\\/]node_modules[\\/](react|react-dom|react-router|scheduler|@remix-run|cookie-es)[\\/]/ },
            { name: "vendor-i18n", priority: 30, test: /[\\/]node_modules[\\/](i18next|react-i18next|html-parse-stringify|void-elements|use-sync-external-store)[\\/]/ },
            { name: "vendor-pdf", priority: 10, test: /[\\/]node_modules[\\/]pdfjs-dist[\\/]/ },
            { name: "vendor-three", priority: 10, test: /[\\/]node_modules[\\/]three[\\/]/ },
            { name: "vendor-grid", priority: 10, test: /[\\/]node_modules[\\/]react-data-grid[\\/]/ },
            { name: "vendor-geo", priority: 10, test: /[\\/]node_modules[\\/](jsts|@turf|flatbush|kdbush|robust-predicates)[\\/]/ },
          ],
        },
      },
    },
  },
});
