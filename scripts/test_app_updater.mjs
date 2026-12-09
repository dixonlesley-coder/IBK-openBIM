// Milestone 9 frontend app updater tests:
// 1. appUpdater.js imports cleanly under Node with no DOM.
// 2. decideUpdateAction covers all modes: none, available, downloading, ready_to_install, tauri_ready.
// 3. api.appUpdateStatus, api.appUpdateCheck, api.appUpdateDownload hit the expected backend routes.
import assert from "node:assert/strict";
import {
  decideUpdateAction,
  TAURI_RESTART_PATH,
  INSTALL_DOWNLOADED_PATH,
} from "../frontend/src/lib/appUpdater.js";
import { api } from "../frontend/src/api.js";

assert.equal(TAURI_RESTART_PATH, "/__otp_desktop/restart-to-update");
assert.equal(INSTALL_DOWNLOADED_PATH, "/__otp_desktop/install-downloaded-update");

// 1. none
assert.deepEqual(decideUpdateAction(), {
  visible: false,
  mode: "none",
  version: "",
  percent: 0,
  releaseUrl: "",
});
assert.deepEqual(
  decideUpdateAction({
    status: { enabled: false, update_available: true, latest_version: "1.2.1", release_url: "https://example.test/r" },
  }),
  {
    visible: false,
    mode: "none",
    version: "1.2.1",
    percent: 0,
    releaseUrl: "https://example.test/r",
  }
);
assert.deepEqual(
  decideUpdateAction({
    status: { enabled: true, update_available: false, current_version: "1.2.0", latest_version: "1.2.0" },
  }),
  {
    visible: false,
    mode: "none",
    version: "1.2.0",
    percent: 0,
    releaseUrl: "",
  }
);

// 2. available (idle or error fallback)
const releaseUrl = "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.2.1";
assert.deepEqual(
  decideUpdateAction({
    status: {
      enabled: true,
      update_available: true,
      latest_version: "1.2.1",
      release_url: releaseUrl,
      download: { state: "idle", percent: 0 },
    },
  }),
  {
    visible: true,
    mode: "available",
    version: "1.2.1",
    percent: 0,
    releaseUrl,
  }
);
assert.deepEqual(
  decideUpdateAction({
    status: {
      enabled: true,
      update_available: true,
      latest_tag: "v1.3.0",
      release_url: releaseUrl,
      download: { state: "error", percent: 15, error: "network" },
    },
  }),
  {
    visible: true,
    mode: "available",
    version: "1.3.0",
    percent: 0,
    releaseUrl,
  }
);

// 3. downloading (rounds and clamps percentage)
assert.deepEqual(
  decideUpdateAction({
    status: {
      enabled: true,
      update_available: true,
      latest_version: "1.2.1",
      release_url: releaseUrl,
      download: { state: "downloading", percent: 42.6 },
    },
  }),
  {
    visible: true,
    mode: "downloading",
    version: "1.2.1",
    percent: 43,
    releaseUrl,
  }
);
assert.equal(
  decideUpdateAction({
    status: {
      enabled: true,
      update_available: true,
      latest_version: "1.2.1",
      download: { state: "downloading", percent: 140 },
    },
  }).percent,
  100
);

// 4. ready_to_install
assert.deepEqual(
  decideUpdateAction({
    status: {
      enabled: true,
      desktop: true,
      local: true,
      update_available: true,
      latest_version: "1.2.1",
      release_url: releaseUrl,
      download: { state: "ready", percent: 100 },
    },
  }),
  {
    visible: true,
    mode: "ready_to_install",
    version: "1.2.1",
    percent: 100,
    releaseUrl,
  }
);

// 5. tauri_ready (takes precedence over backend status & strips leading v)
assert.deepEqual(
  decideUpdateAction({ tauriReadyVersion: "1.2.1" }),
  {
    visible: true,
    mode: "tauri_ready",
    version: "1.2.1",
    percent: 100,
    releaseUrl: "",
  }
);
assert.deepEqual(
  decideUpdateAction({
    status: {
      enabled: false,
      update_available: true,
      latest_version: "1.2.1",
      release_url: releaseUrl,
      download: { state: "downloading", percent: 25 },
    },
    tauriReadyVersion: "v1.2.2",
  }),
  {
    visible: true,
    mode: "tauri_ready",
    version: "1.2.2",
    percent: 100,
    releaseUrl,
  }
);

// 6. api.js update endpoints
const calls = [];
const origFetch = globalThis.fetch;
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url, method: init.method || "GET" });
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    headers: new Map(),
    json: async () => ({ enabled: true, update_available: false }),
  };
};
try {
  await api.appUpdateStatus(false);
  await api.appUpdateStatus(true);
  await api.appUpdateCheck();
  await api.appUpdateDownload();
  assert.deepEqual(calls, [
    { url: "/api/app/update/status", method: "GET" },
    { url: "/api/app/update/status?force=1", method: "GET" },
    { url: "/api/app/update/check", method: "POST" },
    { url: "/api/app/update/download", method: "POST" },
  ]);
} finally {
  globalThis.fetch = origFetch;
}

console.log("app updater ok");
